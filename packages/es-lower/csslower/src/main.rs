//! csslower: a stylesheet on stdin -> CSS that WebKit 534.6 (TouchPad browser) can use.
//!
//! WebKit 534 drops any rule or block it can't parse, so a single modern construct
//! costs a whole rule. The passes, in order:
//!  1. var(): resolve against the sheet's global custom properties (:root, html, body,
//!     and "theme" classes that define many of them, as vanilla-extract emits) plus any
//!     inherited from earlier sheets ($ESL_CSSCTX file); unresolvable declarations go.
//!  2. lightningcss, targets Safari 5: media-query ranges, colours, logical properties,
//!     nesting, and vendor prefixes, flexbox included (the 2009 -webkit-box model).
//!  3. :is()/:where()/:matches()/-webkit-any(): expanded into selector lists where
//!     that is exact (compound arguments, or a complex argument standing alone).
//!  4. flexbox: the 2009 model can't wrap, so -webkit-box is taken back out of
//!     containers that ask for flex-wrap: wrap (they fall back to block flow).
//!     Every rule that asks for wrapping also gets -webkit-box-lines:multiple, which
//!     WebKit 534 parses and cascades but never lays out. It is a marker: utility CSS
//!     (Primer, Bootstrap, Tailwind) sets display:flex and flex-wrap:wrap in separate
//!     rules, so no one rule sees both, and the polyfill re-lays boxes that end up
//!     with the marker (dom.js, "flex-wrap").
//! Exits 1 if the sheet can't be handled; the shim then keeps the original.
//! Context in and out: see run().

use lightningcss::properties::custom::{CustomPropertyName, TokenList, TokenOrValue};
use lightningcss::properties::Property;
use lightningcss::declaration::DeclarationBlock;
use lightningcss::media_query::MediaList;
use lightningcss::rules::{media::MediaRule, CssRule, CssRuleList};
use lightningcss::stylesheet::{MinifyOptions, ParserOptions, PrinterOptions, StyleSheet};
use lightningcss::targets::{Browsers, Targets};
use lightningcss::traits::ToCss;
use lightningcss::visit_types;
use lightningcss::visitor::{Visit, VisitTypes, Visitor};
use std::collections::HashMap;
use std::io::{Read, Write};

const THEME_MIN_PROPS: usize = 50;
const MAX_EXPANSION: usize = 64;

type Vars<'i> = HashMap<String, TokenList<'i>>;

fn targets() -> Targets {
    // logical properties: lightningcss's RTL-safe output is 19 :lang() selectors per
    // rule; physical() below maps them to left-to-right instead.
    Targets {
        browsers: Some(Browsers { safari: Some(5 << 16), ios_saf: Some(4 << 16), ..Browsers::default() }),
        exclude: lightningcss::targets::Features::LogicalProperties,
        ..Targets::default()
    }
}

/// Logical -> physical (left-to-right, top-to-bottom) for one declaration "name:value".
fn physical(decl: &str, out: &mut Vec<String>) {
    let (name, value) = match decl.split_once(':') { Some(x) => x, None => { out.push(decl.to_string()); return } };
    let n = name.trim();
    let single = |p: &str| -> Option<String> {
        let m = [("inline-start", "left"), ("inline-end", "right"), ("block-start", "top"), ("block-end", "bottom")];
        for (l, ph) in m {
            if let Some(base) = p.strip_suffix(l) { return Some(format!("{}{}", base, ph)); }
            if let Some(i) = p.find(&format!("-{}-", l)) {   // border-inline-start-width
                return Some(format!("{}-{}-{}", &p[..i], ph, &p[i + l.len() + 2..]));
            }
        }
        match p {
            "inline-size" => Some("width".into()), "block-size" => Some("height".into()),
            "min-inline-size" => Some("min-width".into()), "max-inline-size" => Some("max-width".into()),
            "min-block-size" => Some("min-height".into()), "max-block-size" => Some("max-height".into()),
            "inset-inline-start" => Some("left".into()), "inset-inline-end" => Some("right".into()),
            "inset-block-start" => Some("top".into()), "inset-block-end" => Some("bottom".into()),
            _ => None,
        }
    };
    // inset (top right bottom left, 1-4 values like margin), inset-inline (left
    // right), inset-block (top bottom): WebKit 534 knows none of them. Facebook's
    // buttons draw their background on a :before sized only by inset.
    let sides: Option<&[&str]> = match n {
        "inset" => Some(&["top", "right", "bottom", "left"]),
        "inset-inline" => Some(&["left", "right"]),
        "inset-block" => Some(&["top", "bottom"]),
        _ => None,
    };
    if let Some(sides) = sides {
        let v = value.trim();
        let (v, imp) = match v.strip_suffix("!important") { Some(x) => (x.trim_end(), "!important"), None => (v, "") };
        let w = split_ws(v);
        let pick = |i: usize| -> String {
            let k = if sides.len() == 2 { match w.len() { 1 => 0, _ => i.min(1) } }
                    else { match (w.len(), i) { (1, _) => 0, (2, 2) => 0, (2, 3) => 1, (3, 3) => 1, (_, i) => i } };
            w.get(k).cloned().unwrap_or_default()
        };
        if (1..=sides.len()).contains(&w.len()) {
            for (i, side) in sides.iter().enumerate() { out.push(format!("{}:{}{}", side, pick(i), imp)); }
            return;
        }
    }
    let n2 = n.strip_prefix("inset-").map(|r| format!("inset-{}", r)).unwrap_or(n.to_string());
    if let Some(p) = single(&n2) {
        let p = p.strip_prefix("inset-").map(|x| x.to_string()).unwrap_or(p);
        out.push(format!("{}:{}", p, value));
        return;
    }
    // shorthands: margin-inline: a [b]  (also padding-, border-, inset-; -block)
    for (axis, a, b) in [("-inline", "left", "right"), ("-block", "top", "bottom")] {
        let base = if n == &axis[1..].replace("inline", "inset-inline") { Some("") } else { None };
        let base = base.or_else(|| n.strip_suffix(axis));
        if let Some(base) = base.or(if n == format!("inset{}", axis) { Some("inset") } else { None }) {
            let (va, vb) = match (base, split_ws(value.trim())) {
                (b, _) if b.starts_with("border") => (value.trim().to_string(), value.trim().to_string()),
                (_, v) if v.len() == 2 => (v[0].clone(), v[1].clone()),
                _ => (value.trim().to_string(), value.trim().to_string()),
            };
            let pre = |side: &str| if base == "inset" { side.to_string() } else { format!("{}-{}", base, side) };
            out.push(format!("{}:{}", pre(a), va));
            out.push(format!("{}:{}", pre(b), vb));
            return;
        }
    }
    let v = value.trim();
    if n == "text-align" && (v == "start" || v == "end") {
        out.push(format!("text-align:{}", if v == "start" { "left" } else { "right" }));
        return;
    }
    if (n == "float" || n == "clear") && (v == "inline-start" || v == "inline-end") {
        out.push(format!("{}:{}", n, if v == "inline-start" { "left" } else { "right" }));
        return;
    }
    out.push(decl.to_string());
}

/// Split a value at top-level whitespace.
fn split_ws(v: &str) -> Vec<String> {
    let (mut out, mut depth, mut cur) = (Vec::new(), 0i32, String::new());
    for c in v.chars() {
        match c {
            '(' => { depth += 1; cur.push(c) }
            ')' => { depth -= 1; cur.push(c) }
            ' ' if depth == 0 => { if !cur.is_empty() { out.push(std::mem::take(&mut cur)) } }
            _ => cur.push(c),
        }
    }
    if !cur.is_empty() { out.push(cur) }
    out
}

/// A real custom property (--name). Lightning CSS also files every property it
/// does not know (float, clear, zoom, ...) as Property::Custom, with an Unknown
/// name: those are ordinary declarations and must be kept.
fn dashed(p: &Property) -> bool {
    matches!(p, Property::Custom(c) if matches!(c.name, CustomPropertyName::Custom(_)))
}

fn print_unknown(rules: &[CssRule]) {
    for r in rules {
        match r {
            CssRule::Style(sr) => for d in sr.declarations.declarations.iter().chain(sr.declarations.important_declarations.iter()) {
                if let Property::Custom(c) = d { if let CustomPropertyName::Unknown(n) = &c.name { eprintln!("unknown {}", n.0); } }
            },
            CssRule::Media(m) => print_unknown(&m.rules.0),
            CssRule::Supports(m) => print_unknown(&m.rules.0),
            _ => {}
        }
    }
}

fn is_global_selector(sel: &str, ncustom: usize) -> bool {
    sel.split(',').all(|s| matches!(s.trim(), ":root" | "html" | "body" | "*" | ":host"))
        || (ncustom >= THEME_MIN_PROPS
            && sel.starts_with('.')
            && sel[1..].chars().all(|c| c.is_ascii_alphanumeric() || c == '-' || c == '_'))
}

fn collect_globals<'i>(ss: &StyleSheet<'i>, vars: &mut Vars<'i>) {
    collect_rules(&ss.rules.0, vars)
}

fn collect_rules<'i>(rules: &[CssRule<'i>], vars: &mut Vars<'i>) {
    for rule in rules {
        if let CssRule::Style(sr) = rule {
            let decls: Vec<&Property> = sr.declarations.declarations.iter()
                .chain(sr.declarations.important_declarations.iter()).collect();
            let ncustom = decls.iter().filter(|p| dashed(p)).count();
            if ncustom == 0 { continue; }
            let sel = match sr.selectors.to_css_string(PrinterOptions::default()) { Ok(s) => s, Err(_) => continue };
            if !is_global_selector(&sel, ncustom) { continue; }
            for p in decls {
                if !dashed(p) { continue; }
                if let Property::Custom(c) = p {
                    let name = c.name.as_ref().to_string();
                    // first theme wins for a name; :root/html/body override themes
                    if ncustom >= THEME_MIN_PROPS && vars.contains_key(&name) { continue; }
                    vars.insert(name, c.value.clone());
                }
            }
        }
    }
}

/// @layer: WebKit 534 drops the whole block. Layered rules lose to unlayered ones,
/// so at the top level their contents move to the front of the sheet (in order of
/// appearance); nested ones (inside @media etc.) are unwrapped in place.
fn unlayer<'i>(rules: &mut Vec<CssRule<'i>>, top: bool) {
    let mut layered = Vec::new();
    let mut rest = Vec::new();
    for r in rules.drain(..) {
        match r {
            CssRule::LayerStatement(_) => {}
            CssRule::LayerBlock(mut b) => {
                unlayer(&mut b.rules.0, false);
                if top { layered.extend(b.rules.0) } else { rest.extend(b.rules.0) }
            }
            CssRule::Media(mut m) => { unlayer(&mut m.rules.0, false); rest.push(CssRule::Media(m)) }
            CssRule::Supports(mut m) => { unlayer(&mut m.rules.0, false); rest.push(CssRule::Supports(m)) }
            other => rest.push(other),
        }
    }
    layered.extend(rest);
    *rules = layered;
}

/// Where var() looks names up: a media block's own definitions first (when the
/// rule is lowered for that block), then the sheet's global ones.
#[derive(Clone, Copy)]
struct Scope<'a, 'i> { top: Option<&'a Vars<'i>>, base: &'a Vars<'i> }

impl<'a, 'i> Scope<'a, 'i> {
    fn get(&self, name: &str) -> Option<&'a TokenList<'i>> {
        self.top.and_then(|t| t.get(name)).or_else(|| self.base.get(name))
    }
}

fn subst<'i>(tl: &TokenList<'i>, vars: Scope<'_, 'i>, depth: u32) -> Option<TokenList<'i>> {
    if depth > 16 { return None; }
    let mut out = Vec::with_capacity(tl.0.len());
    for t in &tl.0 {
        match t {
            TokenOrValue::Var(v) => {
                let name = v.name.ident.0.as_ref();
                if let Some(def) = vars.get(name) {
                    out.extend(subst(def, vars, depth + 1)?.0);
                } else if let Some(fb) = &v.fallback {
                    out.extend(subst(fb, vars, depth + 1)?.0);
                } else {
                    return None;
                }
            }
            TokenOrValue::Function(f) => {
                let mut f2 = f.clone();
                f2.arguments = subst(&f.arguments, vars, depth)?;
                out.push(TokenOrValue::Function(f2));
            }
            other => out.push(other.clone()),
        }
    }
    Some(TokenList(out))
}

fn has_var(tl: &TokenList) -> bool {
    tl.0.iter().any(|t| match t {
        TokenOrValue::Var(_) => true,
        TokenOrValue::Function(f) => has_var(&f.arguments),
        _ => false,
    })
}

struct VarPass<'a, 'i> { vars: Scope<'a, 'i>, resolved: usize, dropped: usize }

impl<'a, 'i> VarPass<'a, 'i> {
    fn fix(&mut self, list: &mut Vec<Property<'i>>) {
        list.retain_mut(|p| match p {
            p if dashed(p) => false,               // WebKit 534 ignores them; less to parse
            // a property Lightning CSS doesn't know: keep it, resolving var() in it
            Property::Custom(c) if has_var(&c.value) => match subst(&c.value, self.vars, 0) {
                Some(v) => { c.value = v; self.resolved += 1; true }
                None => { self.dropped += 1; false }
            },
            Property::Unparsed(u) if has_var(&u.value) => match subst(&u.value, self.vars, 0) {
                Some(v) => { u.value = v; self.resolved += 1; true }
                None => { self.dropped += 1; false }
            },
            _ => true,
        });
    }
}

/// One declaration with var() in it, resolved in `scope`: Some(resolved), or None
/// when a name has no value there. Declarations without var() give None too.
fn resolve_one<'i>(p: &Property<'i>, scope: Scope<'_, 'i>) -> Option<Property<'i>> {
    match p {
        Property::Custom(c) if !dashed(p) && has_var(&c.value) => {
            let mut c2 = c.clone();
            c2.value = subst(&c.value, scope, 0)?;
            Some(Property::Custom(c2))
        }
        Property::Unparsed(u) if has_var(&u.value) => {
            let mut u2 = u.clone();
            u2.value = subst(&u.value, scope, 0)?;
            Some(Property::Unparsed(u2))
        }
        _ => None,
    }
}

fn uses_var(p: &Property) -> bool {
    match p {
        Property::Custom(c) => !dashed(p) && has_var(&c.value),
        Property::Unparsed(u) => has_var(&u.value),
        _ => false,
    }
}

fn prop_css(p: &Property, important: bool) -> String {
    p.to_css_string(important, PrinterOptions::default()).unwrap_or_default()
}

/// Custom properties redefined inside top-level @media blocks (Apple: a gallery
/// tile 930px wide, 688px under max-width:1068px). Resolving only the global value
/// gives the widest layout at every width. So:
/// - a top-level rule that uses such a name gets, after it, a copy of just the
///   declarations that come out differently, inside that same @media (in source
///   order, so a later block still wins, as the original :root overrides did);
/// - a rule already inside @media Q is resolved with Q's own definitions first.
/// Returns how many copies were made.
fn media_vars<'i>(rules: &mut Vec<CssRule<'i>>, base: &Vars<'i>) -> usize {
    // (query text, query, that block's definitions), merged by query text
    let mut blocks: Vec<(String, MediaList<'i>, Vars<'i>)> = Vec::new();
    for r in rules.iter() {
        if let CssRule::Media(m) = r {
            let mut v: Vars = HashMap::new();
            collect_rules(&m.rules.0, &mut v);
            if v.is_empty() { continue; }
            let text = m.query.to_css_string(PrinterOptions::default()).unwrap_or_default();
            match blocks.iter_mut().find(|b| b.0 == text) {
                Some(b) => b.2.extend(v),
                None => blocks.push((text, m.query.clone(), v)),
            }
        }
    }
    if blocks.is_empty() { return 0; }
    let mut copies = 0;
    let mut out = Vec::with_capacity(rules.len());
    for mut r in rules.drain(..) {
        let mut extra = Vec::new();
        match &mut r {
            CssRule::Style(sr) => {
                let d = &sr.declarations;
                if d.declarations.iter().chain(d.important_declarations.iter()).any(uses_var) {
                    let gscope = Scope { top: None, base };
                    for (_, query, mv) in &blocks {
                        let mscope = Scope { top: Some(mv), base };
                        let pick = |list: &Vec<Property<'i>>, imp: bool| -> Vec<Property<'i>> {
                            list.iter().filter(|p| uses_var(p)).filter_map(|p| {
                                let m = resolve_one(p, mscope)?;
                                let g = resolve_one(p, gscope);
                                if g.as_ref().map(|g| prop_css(g, imp)) == Some(prop_css(&m, imp)) { None } else { Some(m) }
                            }).collect()
                        };
                        let nd = pick(&d.declarations, false);
                        let ni = pick(&d.important_declarations, true);
                        if nd.is_empty() && ni.is_empty() { continue; }
                        let mut copy = sr.clone();
                        copy.declarations = DeclarationBlock { declarations: nd, important_declarations: ni };
                        copy.rules = CssRuleList(Vec::new());
                        extra.push(CssRule::Media(MediaRule {
                            query: query.clone(), rules: CssRuleList(vec![CssRule::Style(copy)]), loc: sr.loc,
                        }));
                        copies += 1;
                    }
                }
            }
            CssRule::Media(m) => {
                let text = m.query.to_css_string(PrinterOptions::default()).unwrap_or_default();
                if let Some(b) = blocks.iter().find(|b| b.0 == text) {
                    let mut vp = VarPass { vars: Scope { top: Some(&b.2), base }, resolved: 0, dropped: 0 };
                    let _ = m.rules.visit(&mut vp);
                }
            }
            _ => {}
        }
        out.push(r);
        out.extend(extra);
    }
    *rules = out;
    copies
}

impl<'a, 'i> Visitor<'i> for VarPass<'a, 'i> {
    type Error = ();
    fn visit_types(&self) -> VisitTypes { visit_types!(RULES | PROPERTIES) }
    fn visit_declaration_block(&mut self, d: &mut lightningcss::declaration::DeclarationBlock<'i>) -> Result<(), ()> {
        self.fix(&mut d.declarations);
        self.fix(&mut d.important_declarations);
        Ok(())
    }
}

// ---- text passes over lightningcss's (normalised, minified) output -----------------

/// Split at top-level commas (outside parens, brackets and strings).
fn split_top(s: &str) -> Vec<&str> {
    let (mut out, mut depth, mut start, mut q) = (Vec::new(), 0i32, 0, None::<char>);
    for (i, c) in s.char_indices() {
        if let Some(qc) = q { if c == qc { q = None; } continue; }
        match c {
            '"' | '\'' => q = Some(c),
            '(' | '[' => depth += 1,
            ')' | ']' => depth -= 1,
            ',' if depth == 0 => { out.push(&s[start..i]); start = i + 1; }
            _ => {}
        }
    }
    out.push(&s[start..]);
    out
}

fn has_combinator(s: &str) -> bool {
    let (mut depth, mut q) = (0i32, None::<char>);
    for c in s.chars() {
        if let Some(qc) = q { if c == qc { q = None; } continue; }
        match c {
            '"' | '\'' => q = Some(c),
            '(' | '[' => depth += 1,
            ')' | ']' => depth -= 1,
            ' ' | '>' | '+' | '~' if depth == 0 => return true,
            _ => {}
        }
    }
    false
}

const IS_NAMES: [&str; 5] = [":is(", ":where(", ":matches(", ":-webkit-any(", ":-moz-any("];

/// Expand the first :is()-like at paren depth 0 of one complex selector.
fn expand_one(sel: &str, out: &mut Vec<String>) -> bool {
    let b = sel.as_bytes();
    let (mut depth, mut i, mut q) = (0i32, 0usize, None::<u8>);
    while i < b.len() {
        let c = b[i];
        if let Some(qc) = q { if c == qc { q = None; } i += 1; continue; }
        match c {
            b'"' | b'\'' => q = Some(c),
            b'(' | b'[' => depth += 1,
            b')' | b']' => depth -= 1,
            b':' if depth == 0 => {
                if let Some(name) = IS_NAMES.iter().find(|n| sel[i..].starts_with(*n)) {
                    let open = i + name.len();
                    let (mut d, mut j) = (1i32, open);
                    while j < b.len() && d > 0 { if b[j] == b'(' { d += 1 } else if b[j] == b')' { d -= 1 } j += 1; }
                    if d != 0 { return false; }
                    let (pre, inner, post) = (&sel[..i], &sel[open..j - 1], &sel[j..]);
                    let alone = (pre.is_empty() || pre.ends_with([' ', '>', '+', '~']))
                        && (post.is_empty() || post.starts_with([' ', '>', '+', '~']));
                    for item in split_top(inner) {
                        let item = item.trim();
                        if item.is_empty() { continue; }
                        let s = if has_combinator(item) && !alone {
                            // x:is(A B):y -> A Bx:y (lightningcss's nesting output looks like this)
                            match merge_complex(pre, item, post) { Some(s) => s, None => return false }
                        } else { format!("{}{}{}", pre, item, post) };
                        if !expand_one(&s, out) { return false; }
                        if out.len() > MAX_EXPANSION { return false; }
                    }
                    return true;
                }
            }
            _ => {}
        }
        i += 1;
    }
    out.push(sel.to_string());
    true
}

/// :not(a,b) and :not(:is(a,b)) -> :not(a):not(b), when each item is one simple
/// selector-ish compound (WebKit 534's :not takes a single simple selector).
fn rewrite_not(sel: &str) -> String {
    let mut out = String::with_capacity(sel.len());
    let mut rest = sel;
    while let Some(i) = rest.find(":not(") {
        out.push_str(&rest[..i]);
        let open = i + 5;
        let b = rest.as_bytes();
        let (mut d, mut j) = (1i32, open);
        while j < b.len() && d > 0 { if b[j] == b'(' { d += 1 } else if b[j] == b')' { d -= 1 } j += 1; }
        if d != 0 { out.push_str(&rest[i..]); return out; }
        let mut inner = rest[open..j - 1].trim();
        for n in IS_NAMES {
            if inner.starts_with(n) && inner.ends_with(')') && split_top(inner).len() == 1 {
                inner = &inner[n.len()..inner.len() - 1];
                break;
            }
        }
        let items: Vec<&str> = split_top(inner).into_iter().map(|x| x.trim()).collect();
        if items.len() > 1 && items.iter().all(|x| !has_combinator(x) && !x.is_empty()) {
            for x in items { out.push_str(":not("); out.push_str(&rewrite_not(x)); out.push(')'); }
        } else {
            out.push_str(":not("); out.push_str(&rewrite_not(inner)); out.push(')');
        }
        rest = &rest[j..];
    }
    out.push_str(rest);
    out
}

/// Byte index just past the last top-level combinator, or 0.
fn last_compound_start(s: &str) -> usize {
    let (mut depth, mut q, mut at) = (0i32, None::<char>, 0);
    for (i, c) in s.char_indices() {
        if let Some(qc) = q { if c == qc { q = None; } continue; }
        match c {
            '"' | '\'' => q = Some(c),
            '(' | '[' => depth += 1,
            ')' | ']' => depth -= 1,
            ' ' | '>' | '+' | '~' if depth == 0 => at = i + 1,
            _ => {}
        }
    }
    at
}

/// Byte index of the first top-level combinator, or len.
fn first_compound_end(s: &str) -> usize {
    let (mut depth, mut q) = (0i32, None::<char>);
    for (i, c) in s.char_indices() {
        if let Some(qc) = q { if c == qc { q = None; } continue; }
        match c {
            '"' | '\'' => q = Some(c),
            '(' | '[' => depth += 1,
            ')' | ']' => depth -= 1,
            ' ' | '>' | '+' | '~' if depth == 0 => return i,
            _ => {}
        }
    }
    s.len()
}

fn type_len(c: &str) -> usize {
    c.char_indices().find(|&(_, ch)| !(ch.is_ascii_alphanumeric() || ch == '-' || ch == '_' || ch == '*' || ch == '|'))
        .map(|(i, _)| i).unwrap_or(c.len())
}

/// Merge compound fragments a and b (either may lead with a type selector).
fn merge_compound(a: &str, b: &str) -> Option<String> {
    let (ta, tb) = (type_len(a), type_len(b));
    match (ta > 0, tb > 0) {
        (true, true) => if a[..ta] == b[..tb] || &b[..tb] == "*" { Some(format!("{}{}", a, &b[tb..])) }
                        else if &a[..ta] == "*" { Some(format!("{}{}", b, &a[ta..])) } else { None },
        (false, true) => Some(format!("{}{}", b, a)),
        _ => Some(format!("{}{}", a, b)),
    }
}

fn merge_complex(pre: &str, item: &str, post: &str) -> Option<String> {
    let ps = last_compound_start(pre);
    let (pre_head, pre_c) = pre.split_at(ps);
    let is = last_compound_start(item);
    let (item_head, item_c) = item.split_at(is);
    let pe = first_compound_end(post);
    let (post_c, post_tail) = post.split_at(pe);
    let c = merge_compound(&merge_compound(pre_c, item_c)?, post_c)?;
    Some(format!("{}{}{}{}", pre_head, item_head, c, post_tail))
}

fn expand_prelude(prelude: &str) -> String {
    let prelude = &if prelude.contains(":not(") { rewrite_not(prelude) } else { prelude.to_string() };
    if !IS_NAMES.iter().any(|n| prelude.contains(n)) { return prelude.to_string(); }
    let mut all = Vec::new();
    for sel in split_top(prelude) {
        let mut v = Vec::new();
        if expand_one(sel.trim(), &mut v) { all.extend(v); } else { all.push(sel.trim().to_string()); }
    }
    let mut seen = std::collections::HashSet::new();
    all.retain(|s| seen.insert(s.clone()));
    all.join(",")
}

// ---- calc()/min()/max()/clamp() and viewport units ---------------------------------
// WebKit 534 has none of them. Lengths are folded at the TouchPad's viewport
// (1024x768, 1rem = 16px); a percentage survives only alone (or in the patterns
// lower_math_decl knows), so most layouts get a fixed px value for this screen.

const VW: f64 = 10.24;
const VH: f64 = 7.68;
const REM: f64 = 16.0;

/// A linear length: px + pct%; `num` set when the value is a plain number.
#[derive(Clone, Copy, Debug)]
struct Len { px: f64, pct: f64, num: bool }

struct MathP<'a> { s: &'a [u8], i: usize }

impl<'a> MathP<'a> {
    fn ws(&mut self) { while self.i < self.s.len() && self.s[self.i] == b' ' { self.i += 1; } }
    fn peek(&self) -> u8 { *self.s.get(self.i).unwrap_or(&0) }
    fn expr(&mut self) -> Option<Len> {
        let mut a = self.term()?;
        loop {
            self.ws();
            match self.peek() {
                b'+' | b'-' => {
                    let neg = self.peek() == b'-'; self.i += 1;
                    let b = self.term()?;
                    if a.num != b.num { return None; }
                    let k = if neg { -1.0 } else { 1.0 };
                    a = Len { px: a.px + k * b.px, pct: a.pct + k * b.pct, num: a.num };
                }
                _ => return Some(a),
            }
        }
    }
    fn term(&mut self) -> Option<Len> {
        let mut a = self.factor()?;
        loop {
            self.ws();
            match self.peek() {
                b'*' => { self.i += 1; let b = self.factor()?;
                    a = if a.num { Len { px: a.px * b.px, pct: a.px * b.pct, num: b.num } }
                        else if b.num { Len { px: a.px * b.px, pct: a.pct * b.px, num: false } } else { return None }; }
                b'/' => { self.i += 1; let b = self.factor()?;
                    if !b.num || b.px == 0.0 { return None; }
                    a = Len { px: a.px / b.px, pct: a.pct / b.px, num: a.num }; }
                _ => return Some(a),
            }
        }
    }
    fn args(&mut self) -> Option<Vec<Len>> {
        let mut v = vec![self.expr()?];
        loop {
            self.ws();
            match self.peek() { b',' => { self.i += 1; v.push(self.expr()?); } b')' => { self.i += 1; return Some(v); } _ => return None }
        }
    }
    fn factor(&mut self) -> Option<Len> {
        self.ws();
        let rest = &self.s[self.i..];
        for (name, kind) in [(&b"calc("[..], 0), (b"-webkit-calc(", 0), (b"min(", 1), (b"max(", 2), (b"clamp(", 3)] {
            if rest.starts_with(name) {
                self.i += name.len();
                let a = self.args()?;
                return match kind {
                    0 if a.len() == 1 => Some(a[0]),
                    1 | 2 => {
                        if a.iter().any(|x| x.pct != 0.0) || a.iter().any(|x| x.num != a[0].num) { return None; }
                        let f = if kind == 1 { f64::min } else { f64::max };
                        Some(Len { px: a.iter().skip(1).fold(a[0].px, |m, x| f(m, x.px)), pct: 0.0, num: a[0].num })
                    }
                    3 if a.len() == 3 && a.iter().all(|x| x.pct == 0.0 && x.num == a[0].num) =>
                        Some(Len { px: a[1].px.max(a[0].px).min(a[2].px.max(a[0].px)), pct: 0.0, num: a[0].num }),
                    _ => None,
                };
            }
        }
        if self.peek() == b'(' { self.i += 1; let v = self.expr()?; self.ws(); if self.peek() != b')' { return None; } self.i += 1; return Some(v); }
        let st = self.i;
        if matches!(self.peek(), b'+' | b'-') { self.i += 1; }
        while self.i < self.s.len() && (self.s[self.i].is_ascii_digit() || self.s[self.i] == b'.') { self.i += 1; }
        if self.i < self.s.len() && (self.s[self.i] == b'e' || self.s[self.i] == b'E') && self.s.get(self.i + 1).map_or(false, |c| c.is_ascii_digit() || *c == b'-') {
            self.i += 2; while self.i < self.s.len() && self.s[self.i].is_ascii_digit() { self.i += 1; }
        }
        let n: f64 = std::str::from_utf8(&self.s[st..self.i]).ok()?.parse().ok()?;
        let us = self.i;
        while self.i < self.s.len() && (self.s[self.i].is_ascii_alphabetic() || self.s[self.i] == b'%') { self.i += 1; }
        let unit = std::str::from_utf8(&self.s[us..self.i]).ok()?;
        let px = |k: f64| Some(Len { px: n * k, pct: 0.0, num: false });
        match unit {
            "" => Some(Len { px: n, pct: 0.0, num: true }),
            "px" => px(1.0), "rem" => px(REM), "em" => px(REM), "pt" => px(4.0 / 3.0), "pc" => px(16.0),
            "in" => px(96.0), "cm" => px(96.0 / 2.54), "mm" => px(96.0 / 25.4), "q" | "Q" => px(96.0 / 101.6),
            "vw" | "dvw" | "svw" | "lvw" | "cqw" | "cqi" => px(VW), "vh" | "dvh" | "svh" | "lvh" | "cqh" | "cqb" => px(VH),
            "vmin" | "dvmin" | "svmin" | "lvmin" => px(VH), "vmax" | "dvmax" | "svmax" | "lvmax" => px(VW),
            "%" => Some(Len { px: 0.0, pct: n, num: false }),
            _ => None,
        }
    }
}

fn fmt_num(x: f64) -> String {
    let s = format!("{:.3}", x);
    let s = s.trim_end_matches('0').trim_end_matches('.');
    if s == "-0" { "0".into() } else { s.to_string() }
}

fn len_css(l: Len) -> Option<String> {
    if l.num { return Some(fmt_num(l.px)); }
    if l.pct == 0.0 { return Some(if l.px == 0.0 { "0".into() } else { format!("{}px", fmt_num(l.px)) }); }
    if l.px == 0.0 { return Some(format!("{}%", fmt_num(l.pct))); }
    None
}

const MATH_FUNCS: [&str; 5] = ["calc(", "-webkit-calc(", "min(", "max(", "clamp("];

fn is_vp_unit(u: &str) -> bool {
    matches!(u, "vw" | "vh" | "vmin" | "vmax" | "dvw" | "dvh" | "svw" | "svh" | "lvw" | "lvh" | "dvmin" | "dvmax" | "svmin" | "svmax" | "lvmin" | "lvmax" | "cqw" | "cqh" | "cqi" | "cqb")
}

/// Rewrite math functions and viewport units inside one value. None = can't.
fn fold_value(v: &str) -> Option<String> {
    let b = v.as_bytes();
    let mut out = String::with_capacity(v.len());
    let mut i = 0;
    while i < b.len() {
        let at_start = i == 0 || matches!(b[i - 1], b' ' | b',' | b'(' | b'/');
        if at_start {
            if let Some(f) = MATH_FUNCS.iter().find(|f| v[i..].starts_with(*f)) {
                // function call: find its end, evaluate the whole thing
                let (mut d, mut j) = (0i32, i + f.len() - 1);
                while j < b.len() { if b[j] == b'(' { d += 1 } else if b[j] == b')' { d -= 1; if d == 0 { break } } j += 1; }
                if j >= b.len() { return None; }
                let mut p = MathP { s: v[i..=j].as_bytes(), i: 0 };
                let l = p.factor()?;
                out.push_str(&len_css(l)?);
                i = j + 1;
                continue;
            }
            if b[i].is_ascii_digit() || b[i] == b'.' || ((b[i] == b'-' || b[i] == b'+') && i + 1 < b.len() && (b[i + 1].is_ascii_digit() || b[i + 1] == b'.')) {
                let mut j = i + 1;
                while j < b.len() && (b[j].is_ascii_digit() || b[j] == b'.') { j += 1; }
                let us = j;
                while j < b.len() && b[j].is_ascii_alphabetic() { j += 1; }
                if is_vp_unit(&v[us..j]) {
                    let mut p = MathP { s: v[i..j].as_bytes(), i: 0 };
                    out.push_str(&len_css(p.factor()?)?);
                    i = j;
                    continue;
                }
                out.push_str(&v[i..j]);
                i = j;
                continue;
            }
        }
        if b[i] == b'"' || b[i] == b'\'' {
            let q = b[i]; let st = i; i += 1;
            while i < b.len() && b[i] != q { if b[i] == b'\\' { i += 1; } i += 1; }
            i = (i + 1).min(b.len());
            out.push_str(&v[st..i]);
            continue;
        }
        let ch = v[i..].chars().next().unwrap();
        out.push(ch);
        i += ch.len_utf8();
    }
    Some(out)
}

fn needs_math(v: &str) -> bool {
    MATH_FUNCS.iter().any(|f| v.contains(f))
        || ["vw", "vh", "vmin", "vmax", "cqw", "cqi", "cqh"].iter().any(|u| v.contains(u))
}

/// One declaration with math in it -> declarations WebKit 534 can use.
fn lower_math_decl(decl: &str, out: &mut Vec<String>) {
    let (name, value) = match decl.split_once(':') { Some(x) => x, None => { out.push(decl.into()); return } };
    if name.starts_with("--") || !needs_math(value) { out.push(decl.into()); return; }
    let (value, imp) = match value.strip_suffix("!important") { Some(v) => (v.trim_end(), "!important"), None => (value, "") };
    if let Some(v) = fold_value(value) { out.push(format!("{}:{}{}", name, v, imp)); return; }
    // width:min(P%,Xpx) -> width:P%;max-width:X   (and max() -> min-width; same for height)
    let v = value.trim();
    for (f, cap) in [("min(", "max-"), ("max(", "min-")] {
        if v.starts_with(f) && v.ends_with(')') && matches!(name, "width" | "height") {
            let inner = &v[f.len()..v.len() - 1];
            let items: Vec<&str> = split_top(inner).into_iter().map(|x| x.trim()).collect();
            let pcts: Vec<&&str> = items.iter().filter(|x| x.ends_with('%') && x[..x.len() - 1].parse::<f64>().is_ok()).collect();
            let rest: Vec<String> = items.iter().filter(|x| !x.ends_with('%')).filter_map(|x| fold_value(x)).collect();
            if pcts.len() == 1 && rest.len() == items.len() - 1 && rest.len() == 1 {
                out.push(format!("{}:{}{}", name, pcts[0], imp));
                out.push(format!("{}{}:{}{}", cap, name, rest[0], imp));
                return;
            }
        }
    }
    // max-width:min(P%,X) -> max-width:X (the percentage cap is the box itself, usually)
    if v.starts_with("min(") && name.starts_with("max-") {
        let inner = &v[4..v.len() - 1];
        if let Some(x) = split_top(inner).into_iter().map(|x| x.trim()).filter(|x| !x.contains('%')).filter_map(|x| fold_value(x)).next() {
            out.push(format!("{}:{}{}", name, x, imp));
            return;
        }
    }
    out.push(decl.into());   // WebKit drops it; an earlier fallback, if any, stays
}

const REPLACED: [&str; 7] = ["img", "video", "iframe", "canvas", "svg", "object", "embed"];

/// aspect-ratio (Safari 15) -> a definite height: from a px width, else the
/// padding-bottom box (percent of the containing block's width).
fn fix_aspect(sel: &str, decls: &mut Vec<String>) {
    let ar = match decls.iter().position(|d| d.starts_with("aspect-ratio:")) { Some(i) => i, None => return };
    if decls.iter().any(|d| d.starts_with("height:") || d.starts_with("padding-bottom:") || d.starts_with("padding:")) { return; }
    let subject_replaced = split_top(sel).iter().any(|s| {
        let c = &s[last_compound_start(s)..];
        REPLACED.iter().any(|t| c.starts_with(t) && !c[t.len()..].starts_with(|ch: char| ch.is_ascii_alphanumeric() || ch == '-'))
    });
    if subject_replaced { return; }
    let v = decls[ar]["aspect-ratio:".len()..].replace("auto", "");
    let v = v.trim();
    let (w, h) = match v.split_once('/') {
        Some((a, b)) => (a.trim().parse::<f64>().ok(), b.trim().parse::<f64>().ok()),
        None => (v.parse::<f64>().ok(), Some(1.0)),
    };
    let (w, h) = match (w, h) { (Some(w), Some(h)) if w > 0.0 && h > 0.0 => (w, h), _ => return };
    let width = decls.iter().rev().find(|d| d.starts_with("width:")).map(|d| d[6..].trim().to_string());
    let fmt = |x: f64| { let s = format!("{:.4}", x); s.trim_end_matches('0').trim_end_matches('.').to_string() };
    match width.as_deref() {
        Some(px) if px.ends_with("px") && px[..px.len() - 2].parse::<f64>().is_ok() => {
            let n: f64 = px[..px.len() - 2].parse().unwrap();
            decls.push(format!("height:{}px", fmt(n * h / w)));
        }
        Some(pc) if pc.ends_with('%') && pc[..pc.len() - 1].parse::<f64>().is_ok() => {
            let n: f64 = pc[..pc.len() - 1].parse().unwrap();
            decls.push("height:0".into());
            decls.push(format!("padding-bottom:{}%", fmt(n * h / w)));
        }
        None | Some("auto") => {
            decls.push("height:0".into());
            decls.push(format!("padding-bottom:{}%", fmt(100.0 * h / w)));
        }
        _ => {}
    }
}

/// In a declaration block: wrapping flex containers lose the 2009 -webkit-box model.
fn fix_block(sel: &str, body: &str) -> String {
    let body = &if needs_math(body) {
        let mut v = Vec::new();
        for d in split_decls(body) { lower_math_decl(d, &mut v); }
        v.join(";")
    } else { body.to_string() };
    let body = &if body.contains("aspect-ratio:") {
        let mut v: Vec<String> = split_decls(body).into_iter().map(|s| s.to_string()).collect();
        fix_aspect(sel, &mut v);
        v.join(";")
    } else { body.to_string() };
    let body = &if body.contains("inline") || body.contains("block") || body.contains("inset") || body.contains("start") || body.contains("end") {
        let mut v = Vec::new();
        for d in split_decls(body) { physical(d, &mut v); }
        v.join(";")
    } else { body.to_string() };
    // the wrapping declaration, if any: flex-wrap:wrap|wrap-reverse, or a flex-flow with wrap
    let wrap = split_decls(body).into_iter().map(|d| d.trim()).find(|d| {
        let (n, v) = match d.split_once(':') { Some(x) => x, None => return false };
        (n == "flex-wrap" || n == "flex-flow") && v.split(|c: char| c == ' ' || c == '!').any(|t| t == "wrap" || t == "wrap-reverse")
    });
    let wrap = match wrap { Some(w) => w, None => return body.to_string() };
    let marker = if wrap.ends_with("!important") { "-webkit-box-lines:multiple!important" } else { "-webkit-box-lines:multiple" };
    let mut v: Vec<&str> = split_decls(body).into_iter()
        .filter(|d| { let d = d.trim(); !(d == "display:-webkit-box" || d == "display:-webkit-inline-box" || d.starts_with("-webkit-box-")) })
        .collect();
    v.push(marker);
    v.join(";")
}

fn split_decls(body: &str) -> Vec<&str> {
    let (mut out, mut depth, mut start, mut q) = (Vec::new(), 0i32, 0, None::<char>);
    for (i, c) in body.char_indices() {
        if let Some(qc) = q { if c == qc { q = None; } continue; }
        match c {
            '"' | '\'' => q = Some(c),
            '(' => depth += 1,
            ')' => depth -= 1,
            ';' if depth == 0 => { out.push(&body[start..i]); start = i + 1; }
            _ => {}
        }
    }
    if start < body.len() { out.push(&body[start..]); }
    out
}

/// Walk the stylesheet text: rewrite rule preludes and declaration blocks.
fn text_passes(css: &str) -> String {
    let b = css.as_bytes();
    let mut out = String::with_capacity(css.len() + css.len() / 8);
    let mut i = 0;
    let mut stack: Vec<bool> = Vec::new();   // true = block holds rules, false = declarations
    let mut start = 0;
    let mut last_rule = String::new();   // lightningcss writes :-webkit-any and :is twins
    while i < b.len() {
        let c = b[i];
        match c {
            b'"' | b'\'' => { let q = c; i += 1; while i < b.len() && b[i] != q { if b[i] == b'\\' { i += 1; } i += 1; } }
            b'{' => {
                let prelude = &css[start..i];
                let in_rules = stack.last().copied().unwrap_or(true);
                if !in_rules {
                    // nested block inside declarations (shouldn't happen after lightningcss): copy
                    out.push_str(prelude); out.push('{'); stack.push(false);
                } else if prelude.trim_start().starts_with('@') {
                    let p = prelude.trim_start();
                    let holds_rules = p.starts_with("@media") || p.starts_with("@supports") || p.starts_with("@document")
                        || p.starts_with("@-moz-document") || p.starts_with("@keyframes") || p.starts_with("@-webkit-keyframes")
                        || p.starts_with("@layer") || p.starts_with("@container");
                    out.push_str(prelude); out.push('{'); stack.push(holds_rules);
                } else {
                    let sel = expand_prelude(prelude);
                    // declaration block: copy to the matching '}' then fix flex
                    let body_start = i + 1;
                    let (mut d, mut j) = (1i32, i + 1);
                    while j < b.len() && d > 0 {
                        match b[j] {
                            b'"' | b'\'' => { let q = b[j]; j += 1; while j < b.len() && b[j] != q { if b[j] == b'\\' { j += 1; } j += 1; } }
                            b'{' => d += 1,
                            b'}' => d -= 1,
                            _ => {}
                        }
                        j += 1;
                    }
                    let body = &css[body_start..j.saturating_sub(1).max(body_start)];
                    let rule = format!("{}{{{}}}", sel, fix_block(&sel, body));
                    if rule != last_rule { out.push_str(&rule); last_rule = rule; }
                    i = j; start = j; continue;
                }
                start = i + 1;
            }
            b'}' => { out.push_str(&css[start..i]); out.push('}'); stack.pop(); start = i + 1; }
            b';' if stack.last().copied().unwrap_or(true) => { out.push_str(&css[start..=i]); start = i + 1; }
            _ => {}
        }
        i += 1;
    }
    out.push_str(&css[start.min(css.len())..]);
    out
}

fn popts<'o>() -> ParserOptions<'o> { ParserOptions { error_recovery: true, ..ParserOptions::default() } }

const SRC_MARK: &str = "\n/*@@eslsrc@@*/\n";
const VARS_MARK: &str = "\n/*@@eslvars@@*/\n";

/// Input: [context CSS (earlier sheets' global custom properties) SRC_MARK] sheet.
/// Output: lowered sheet [VARS_MARK this sheet's global custom properties].
fn run(input: &str) -> Result<String, String> {
    let (ctx_src, src) = match input.find(SRC_MARK) {
        Some(i) => (input[..i].to_string(), &input[i + SRC_MARK.len()..]),
        None => (String::new(), input),
    };
    // pass 1: var()
    let mut ss = StyleSheet::parse(src, popts()).map_err(|e| e.to_string())?;
    unlayer(&mut ss.rules.0, true);
    if std::env::var_os("ESL_UNKNOWN").is_some() { print_unknown(&ss.rules.0); }
    let ctx_ss = StyleSheet::parse(&ctx_src, popts()).ok();
    let mut vars: Vars = HashMap::new();
    if let Some(c) = &ctx_ss { collect_globals(c, &mut vars); }
    let before = vars.len();
    collect_globals(&ss, &mut vars);
    // this sheet's global custom properties, for the shim to hand to later sheets
    // of the same origin: one ":root{--a:v;--b:v}" rule, names sorted
    let mut own: Vars = HashMap::new();
    collect_globals(&ss, &mut own);
    let mut names: Vec<&String> = own.keys().collect();
    names.sort();
    let mut mine = String::new();
    for n in names {
        let p = Property::Custom(lightningcss::properties::custom::CustomProperty {
            name: lightningcss::properties::custom::CustomPropertyName::from(lightningcss::values::string::CowArcStr::from(n.clone())),
            value: own[n].clone(),
        });
        if let Ok(t) = p.to_css_string(false, PrinterOptions { minify: true, ..PrinterOptions::default() }) {
            if !mine.is_empty() { mine.push(';'); }
            mine.push_str(&t);
        }
    }
    if !mine.is_empty() { mine = format!(":root{{{}}}", mine); }
    let _ = before;
    let mcopies = media_vars(&mut ss.rules.0, &vars);
    let mut vp = VarPass { vars: Scope { top: None, base: &vars }, resolved: 0, dropped: 0 };
    ss.visit(&mut vp).map_err(|_| "visit".to_string())?;
    let stage1 = ss.to_css(PrinterOptions::default()).map_err(|e| e.to_string())?.code;
    // pass 2: lightningcss lowering + prefixes for Safari 5
    let mut ss2 = StyleSheet::parse(&stage1, popts()).map_err(|e| e.to_string())?;
    ss2.minify(MinifyOptions { targets: targets(), ..MinifyOptions::default() }).map_err(|e| e.to_string())?;
    let stage2 = ss2.to_css(PrinterOptions { minify: true, targets: targets(), ..PrinterOptions::default() })
        .map_err(|e| e.to_string())?.code;
    if std::env::var_os("ESL_STAGES").is_some() { eprintln!("stage1: {}\nstage2: {}", stage1, stage2); }
    // passes 3 + 4
    let mut out = text_passes(&stage2);
    if out.is_empty() { out.push_str("/**/"); }   // empty output reads as a failure to the shim
    if !mine.is_empty() { out.push_str(VARS_MARK); out.push_str(&mine); }
    if std::env::var_os("ESL_VERBOSE").is_some() {
        eprintln!("vars: {} known, {} resolved, {} dropped, {} media copies; {} -> {} bytes", vars.len(), vp.resolved, vp.dropped, mcopies, src.len(), out.len());
    }
    Ok(out)
}

const NAME: &str = "csslower";

// A helper must never abort: on the device every abort is a SIGABRT and leaves an
// rdxd crash report. The shim only needs exit status 1 ("can't lower this": it is
// remembered and the original is used). So a panic unwinds and is caught here,
// and the work runs on a thread with a big stack, because the parser and the
// passes recurse and a stack overflow on deeply nested input would abort too.
// The stack is virtual: only the pages touched cost memory.
const STACK: usize = 256 << 20;

// Nesting the parser could not survive even on the big stack (100000 fits,
// 200000 overflows on the PC). Real scripts and sheets nest a few hundred deep.
// Counted crudely over every bracket, strings and comments included: a false
// alarm only means the input is passed through unlowered.
const MAX_DEPTH: i64 = 20000;

fn too_deep(src: &str) -> bool {
    let (mut d, mut max) = (0i64, 0i64);
    for b in src.bytes() {
        match b {
            b'(' | b'[' | b'{' => { d += 1; if d > max { max = d; } }
            b')' | b']' | b'}' => d -= 1,
            _ => {}
        }
    }
    max > MAX_DEPTH
}

fn main() {
    std::panic::set_hook(Box::new(|info| eprintln!("{}: panic: {}", NAME, info)));
    let worker = std::thread::Builder::new().stack_size(STACK).spawn(|| {
        // ESL_TEST_PANIC: panic on purpose, to check that it is caught (exit 1)
        if std::env::var_os("ESL_TEST_PANIC").is_some() { panic!("ESL_TEST_PANIC"); }
        real_main()
    });
    match worker.map(|w| w.join()) {
        Ok(Ok(())) => {}
        Ok(Err(_)) => std::process::exit(1),  // panicked: the hook printed why
        Err(e) => { eprintln!("{}: no worker thread: {}", NAME, e); std::process::exit(1); }
    }
}

fn real_main() {
    let mut src = String::new();
    if std::io::stdin().read_to_string(&mut src).is_err() { std::process::exit(1); }
    if too_deep(&src) {
        eprintln!("{}: nested deeper than {}", NAME, MAX_DEPTH);
        std::process::exit(1);
    }
    match run(&src) {
        Ok(out) => { let _ = std::io::stdout().write_all(out.as_bytes()); }
        Err(e) => { eprintln!("csslower: {}", e); std::process::exit(1); }
    }
}
