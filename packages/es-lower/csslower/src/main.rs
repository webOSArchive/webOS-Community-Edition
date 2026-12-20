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

/// A theme: many custom properties under one class (`.theme-light`) or under
/// attribute selectors on the root (GitHub: `[data-color-mode=light][data-light-theme=light]`).
/// The page's actual attributes aren't known here, so the default look is taken:
/// themes whose selector names a dark, high-contrast, colour-blind or dimmed variant
/// are left out, and of the rest the first wins.
fn is_theme_selector(sel: &str) -> bool {
    let attr_only = |p: &str| {
        let p = p.trim();
        let p = p.strip_prefix(":root").or_else(|| p.strip_prefix("html")).unwrap_or(p);
        if !p.starts_with('[') || !p.ends_with(']') { return false; }
        let mut depth = 0i32;
        for c in p.chars() {
            match c { '[' => depth += 1, ']' => depth -= 1, ' ' | '>' | '+' | '~' if depth == 0 => return false, _ => {} }
        }
        depth == 0
    };
    let class_only = |p: &str| { let p = p.trim(); p.starts_with('.') && p[1..].chars().all(|c| c.is_ascii_alphanumeric() || c == '-' || c == '_') };
    let root = |p: &str| matches!(p.trim(), ":root" | "html");
    // Primer Brand: `:root,[data-color-mode=light],[data-color-mode=auto]`
    sel.split(',').all(|p| class_only(p) || attr_only(p) || root(p)) && !sel.split(',').all(root)
}

fn theme_variant(sel: &str) -> bool {
    let l = sel.to_ascii_lowercase();
    ["dark", "contrast", "colorblind", "tritanopia", "protanopia", "deuteranopia", "dimmed"].iter().any(|w| l.contains(w))
}

fn is_global_selector(sel: &str, ncustom: usize) -> bool {
    sel.split(',').all(|s| matches!(s.trim(), ":root" | "html" | "body" | "*" | ":host"))
        || ((ncustom >= THEME_MIN_PROPS || has_root_part(sel)) && is_theme_selector(sel) && !theme_variant(sel))
}

/// `:root,[data-color-mode=light]`: the default theme, however few names it has
fn has_root_part(sel: &str) -> bool { sel.split(',').any(|p| matches!(p.trim(), ":root" | "html")) }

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
                    if ncustom >= THEME_MIN_PROPS && !has_root_part(&sel) && vars.contains_key(&name) { continue; }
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

/// Theme islands. Primer (GitHub) switches theme on any element: the logged-out
/// header is `<header data-color-mode=dark data-dark-theme=dark>` inside a light page,
/// and its variables take the dark theme's values there. var() is resolved once,
/// to the default theme, so the island kept its dark background with dark text.
/// The plain dark theme (one theme rule whose selector says dark, like
/// `[data-color-mode=dark][data-dark-theme=dark]`) is the island: every rule whose
/// var()s come out differently there gets a copy after it, with just those
/// declarations, for elements inside the island and for the island element itself.
/// Its variables travel between sheets as `--esldark-<name>`, its selector as
/// `--esldarksel`.
const ISLAND_PREFIX: &str = "--esldark-";
const ISLAND_SEL: &str = "--esldarksel";
const ISLAND_MIN_PROPS: usize = 20;

fn plain_dark(sel: &str) -> bool {
    let l = sel.to_ascii_lowercase();
    l.contains("dark") && !["contrast", "colorblind", "tritanopia", "protanopia", "deuteranopia", "dimmed"].iter().any(|w| l.contains(w))
}

/// (selector, variables) of this sheet's dark island theme, if it has one
fn collect_island<'i>(rules: &[CssRule<'i>]) -> Option<(String, Vars<'i>)> {
    let mut found: Option<(String, Vars<'i>)> = None;
    for rule in rules {
        if let CssRule::Style(sr) = rule {
            let decls: Vec<&Property> = sr.declarations.declarations.iter()
                .chain(sr.declarations.important_declarations.iter()).collect();
            let ncustom = decls.iter().filter(|p| dashed(p)).count();
            if ncustom < ISLAND_MIN_PROPS { continue; }
            let sel = match sr.selectors.to_css_string(PrinterOptions::default()) { Ok(s) => s, Err(_) => continue };
            if !is_theme_selector(&sel) || !plain_dark(&sel) { continue; }
            let first = split_top(&sel).first().map(|s| s.trim().to_string()).unwrap_or_default();
            if first.is_empty() { continue; }
            let f = found.get_or_insert_with(|| (first, HashMap::new()));
            for p in decls {
                if let Property::Custom(c) = p { if dashed(p) { f.1.insert(c.name.as_ref().to_string(), c.value.clone()); } }
            }
        }
    }
    found
}

/// S with the island's attributes on its own last compound (before a pseudo-element)
fn on_self(sel: &str, isl: &str) -> String {
    for pe in ["::", ":before", ":after", ":first-line", ":first-letter", ":placeholder", ":-webkit-"] {
        if let Some(i) = sel.rfind(pe) {
            let tail = &sel[i..];
            if !tail.contains(' ') && !tail.contains('>') { return format!("{}{}{}", &sel[..i], isl, tail); }
        }
    }
    format!("{}{}", sel, isl)
}

fn island_copies<'i>(rules: &mut Vec<CssRule<'i>>, base: &Vars<'i>, isl: &Vars<'i>, sel: &str) -> usize {
    let mut copies = 0;
    let mut out = Vec::with_capacity(rules.len());
    for mut r in rules.drain(..) {
        let mut extra: Vec<CssRule<'i>> = Vec::new();
        match &mut r {
            CssRule::Style(sr) => {
                let d = &sr.declarations;
                if d.declarations.iter().chain(d.important_declarations.iter()).any(uses_var) {
                    let gscope = Scope { top: None, base };
                    let iscope = Scope { top: Some(isl), base };
                    let mut text = String::new();
                    for (list, imp) in [(&d.declarations, false), (&d.important_declarations, true)] {
                        for p in list.iter().filter(|p| uses_var(p)) {
                            if let Some(m) = resolve_one(p, iscope) {
                                let mt = prop_css(&m, imp);
                                if resolve_one(p, gscope).map(|g| prop_css(&g, imp)) != Some(mt.clone()) {
                                    if !text.is_empty() { text.push(';'); }
                                    text.push_str(&mt);
                                }
                            }
                        }
                    }
                    if !text.is_empty() {
                        if let Ok(own) = sr.selectors.to_css_string(PrinterOptions::default()) {
                            let mut sels = Vec::new();
                            for part in split_top(&own) {
                                let p = part.trim();
                                sels.push(format!("{} {}", sel, p));
                                sels.push(on_self(p, sel));
                            }
                            let css: &'static str = Box::leak(format!("{}{{{}}}", sels.join(","), text).into_boxed_str());
                            if let Ok(ss) = StyleSheet::parse(css, popts()) {
                                for nr in ss.rules.0 { extra.push(nr); copies += 1; }
                            }
                        }
                    }
                }
            }
            CssRule::Media(m) => { copies += island_copies(&mut m.rules.0, base, isl, sel); }
            CssRule::Supports(m) => { copies += island_copies(&mut m.rules.0, base, isl, sel); }
            _ => {}
        }
        out.push(r);
        out.extend(extra);
    }
    *rules = out;
    copies
}

/// Component-scoped custom properties: names defined only on ordinary rules (Primer's
/// `.PageLayoutRoot{--pane-width-large:100%}`, with @media variants), never globally.
/// var() of such a name had no value, so the declaration was dropped. A rule that uses
/// one gets, after it, a copy for elements inside each defining selector S (`S X`)
/// and, when S is one compound, for the defining element itself (`X` with S's
/// classes added); a definer's @media variants get copies in the same @media.
/// Names with more than SCOPED_MAX_DEFINERS definers are skipped (too generic to pay
/// for), and a sheet gets at most SCOPED_MAX_COPIES copies.
const SCOPED_MAX_DEFINERS: usize = 8;
const SCOPED_MAX_COPIES: usize = 3000;

fn var_names(tl: &TokenList, out: &mut Vec<String>) {
    for t in &tl.0 {
        match t {
            TokenOrValue::Var(v) => {
                out.push(v.name.ident.0.as_ref().to_string());
                if let Some(f) = &v.fallback { var_names(f, out); }
            }
            TokenOrValue::Function(f) => var_names(&f.arguments, out),
            _ => {}
        }
    }
}

fn prop_var_names(p: &Property) -> Vec<String> {
    let mut v = Vec::new();
    match p {
        Property::Custom(c) if !dashed(p) => var_names(&c.value, &mut v),
        Property::Unparsed(u) => var_names(&u.value, &mut v),
        _ => {}
    }
    v
}

struct Definer<'i> { sel: String, own: Vars<'i>, media: Vec<(MediaList<'i>, Vars<'i>)> }

/// Whether one of `sel`'s compounds includes every simple selector of compound `c`
/// (`.card .t` has `.card`; `.a.b>.x` has `.b`).
fn has_compound(sel: &str, c: &str) -> bool {
    let simple = |s: &str| -> Vec<String> {
        let mut out = Vec::new(); let mut cur = String::new(); let mut depth = 0i32;
        for ch in s.chars() {
            if depth == 0 && (ch == '.' || ch == '#' || ch == '[' || ch == ':') && !cur.is_empty() && !cur.ends_with(':') { out.push(std::mem::take(&mut cur)); }
            match ch { '(' | '[' => depth += 1, ')' | ']' => depth -= 1, _ => {} }
            cur.push(ch);
        }
        if !cur.is_empty() { out.push(cur); }
        out
    };
    let want = simple(c.trim());
    if want.is_empty() { return false; }
    let mut depth = 0i32; let mut comp = String::new(); let mut comps = Vec::new();
    for ch in sel.chars() {
        match ch {
            '(' | '[' => { depth += 1; comp.push(ch) }
            ')' | ']' => { depth -= 1; comp.push(ch) }
            ' ' | '>' | '+' | '~' if depth == 0 => { if !comp.is_empty() { comps.push(std::mem::take(&mut comp)); } }
            _ => comp.push(ch),
        }
    }
    if !comp.is_empty() { comps.push(comp); }
    comps.iter().any(|k| { let have = simple(k); want.iter().all(|w| have.contains(w)) })
}

/// The definer shares an #id or a .class with one of the rule's compounds: the same
/// element, so its other simple selectors go into that compound.
/// `#nav.light` + `#nav.open .link` -> `#nav.open.light .link`;
/// `.lv[data-cap]` + `.lv>*` -> `.lv[data-cap]>*`.
fn merge_on_shared(sel: &str, def: &str) -> Option<String> {
    if !single_compound(def) { return None; }
    if let Some(m) = merge_on_id(sel, def) { return Some(m); }
    let d = def.trim();
    // the definer's simple selectors
    let mut simples: Vec<String> = Vec::new(); let mut cur = String::new(); let mut depth = 0i32;
    for ch in d.chars() {
        if depth == 0 && (ch == '.' || ch == '#' || ch == '[' || ch == ':') && !cur.is_empty() && !cur.ends_with(':') { simples.push(std::mem::take(&mut cur)); }
        match ch { '(' | '[' => depth += 1, ')' | ']' => depth -= 1, _ => {} }
        cur.push(ch);
    }
    if !cur.is_empty() { simples.push(cur); }
    let classes: Vec<&String> = simples.iter().filter(|s| s.starts_with('.')).collect();
    if classes.is_empty() { return None; }
    // compounds of sel, with their spans
    let b = sel.as_bytes(); let mut spans = Vec::new(); let mut st = 0; let mut dep = 0i32;
    for (i, &c) in b.iter().enumerate() {
        match c { b'(' | b'[' => dep += 1, b')' | b']' => dep -= 1, b' ' | b'>' | b'+' | b'~' if dep == 0 => { if i > st { spans.push((st, i)); } st = i + 1; } _ => {} }
    }
    if st < b.len() { spans.push((st, b.len())); }
    for (a, e) in spans {
        let comp = &sel[a..e];
        let has = |s: &str| { let mut f = 0; while let Some(i) = comp[f..].find(s) { let end = f + i + s.len(); if end == comp.len() || !comp[end..].starts_with(|c: char| c.is_ascii_alphanumeric() || c == '-' || c == '_') { return true; } f = end; } false };
        if classes.iter().any(|c| has(c)) {
            // insert the missing simple selectors before any pseudo-element/class tail
            let add: String = simples.iter().filter(|s| !has(s)).cloned().collect();
            let cut = comp.find("::").or_else(|| comp.find(':')).unwrap_or(comp.len());
            return Some(format!("{}{}{}{}", &sel[..a + cut], add, &comp[cut..], &sel[e..]));
        }
    }
    None
}

fn merge_on_id(sel: &str, def: &str) -> Option<String> {
    if !single_compound(def) { return None; }
    let d = def.trim();
    let id_start = d.find('#')?;
    let id_end = d[id_start + 1..].find(|c: char| !(c.is_ascii_alphanumeric() || c == '-' || c == '_')).map(|i| id_start + 1 + i).unwrap_or(d.len());
    let id = &d[id_start..id_end];
    let rest = format!("{}{}", &d[..id_start], &d[id_end..]);
    // find the id in sel as a whole token
    let mut from = 0;
    while let Some(i) = sel[from..].find(id) {
        let at = from + i;
        let end = at + id.len();
        if end == sel.len() || !sel[end..].starts_with(|c: char| c.is_ascii_alphanumeric() || c == '-' || c == '_') {
            // end of that compound
            let mut depth = 0i32; let mut j = end;
            for (k, ch) in sel[end..].char_indices() {
                match ch { '(' | '[' => depth += 1, ')' | ']' => depth -= 1, ' ' | '>' | '+' | '~' if depth == 0 => { j = end + k; break; } _ => {} }
                j = end + k + ch.len_utf8();
            }
            return Some(format!("{}{}{}", &sel[..j], rest, &sel[j..]));
        }
        from = end;
    }
    None
}

fn single_compound(sel: &str) -> bool {
    let mut depth = 0i32;
    for c in sel.trim().chars() {
        match c { '(' | '[' => depth += 1, ')' | ']' => depth -= 1, ' ' | '>' | '+' | '~' | ',' if depth == 0 => return false, _ => {} }
    }
    true
}

fn scoped_copies<'i>(rules: &mut Vec<CssRule<'i>>, base: &Vars<'i>, src_len: usize) -> usize {
    let budget = std::cell::Cell::new((src_len / 8).max(20_000));
    // definitions of names the global scope lacks, by selector
    let mut defs: Vec<Definer<'i>> = Vec::new();
    let add = |defs: &mut Vec<Definer<'i>>, sr: &lightningcss::rules::style::StyleRule<'i>, media: Option<&MediaList<'i>>| {
        let mut v: Vars = HashMap::new();
        for p in sr.declarations.declarations.iter().chain(sr.declarations.important_declarations.iter()) {
            if let Property::Custom(c) = p {
                // a bare 0 is a placeholder the page fills in at run time (Primer's
                // PageLayout: --pane-width-size:0 until an inline style sets it);
                // applying it made the sidebar 0 wide
                let placeholder = { let t = prop_css(p, false); let v = t.splitn(2, ':').nth(1).unwrap_or("").trim(); v == "0" || v == "0px" };
                if dashed(p) && !placeholder && !base.contains_key(c.name.as_ref()) { v.insert(c.name.as_ref().to_string(), c.value.clone()); }
            }
        }
        if v.is_empty() { return; }
        let sel = match sr.selectors.to_css_string(PrinterOptions::default()) { Ok(s) => s, Err(_) => return };
        // :root/html/body definitions (in @media too) are the global passes' business
        if sel.split(',').any(|p| matches!(p.trim(), ":root" | "html" | "body" | "*" | ":host")) || is_global_selector(&sel, sr.declarations.declarations.iter().filter(|p| dashed(p)).count()) { return; }
        let d = match defs.iter_mut().position(|d| d.sel == sel) {
            Some(i) => &mut defs[i],
            None => { defs.push(Definer { sel, own: HashMap::new(), media: Vec::new() }); defs.last_mut().unwrap() }
        };
        match media {
            None => d.own.extend(v),
            Some(q) => d.media.push((q.clone(), v)),
        }
    };
    for r in rules.iter() {
        match r {
            CssRule::Style(sr) => add(&mut defs, sr, None),
            CssRule::Media(m) => for r2 in &m.rules.0 { if let CssRule::Style(sr) = r2 { add(&mut defs, sr, Some(&m.query)); } },
            _ => {}
        }
    }
    if defs.is_empty() { return 0; }
    // name -> definers
    let mut by_name: HashMap<String, Vec<usize>> = HashMap::new();
    for (i, d) in defs.iter().enumerate() {
        let mut names: Vec<&String> = d.own.keys().collect();
        for (_, mv) in &d.media { names.extend(mv.keys()); }
        names.sort(); names.dedup();
        for n in names { by_name.entry(n.clone()).or_default().push(i); }
    }
    by_name.retain(|_, v| v.len() <= SCOPED_MAX_DEFINERS);
    let mut copies = 0;
    let emit = |text: &str, out: &mut Vec<CssRule<'i>>| -> usize {
        // a byte budget: selector lists multiply (parts x definers x 2)
        if text.len() > budget.get() || text.len() > 3000 { return 0; }
        budget.set(budget.get() - text.len());
        let css: &'static str = Box::leak(text.to_string().into_boxed_str());
        match StyleSheet::parse(css, popts()) { Ok(ss) => { let n = ss.rules.0.len(); out.extend(ss.rules.0); n } Err(_) => 0 }
    };
    fn walk<'i>(rules: &mut Vec<CssRule<'i>>, base: &Vars<'i>, defs: &[Definer<'i>], by_name: &HashMap<String, Vec<usize>>,
                outer: Option<String>, copies: &mut usize, emit: &dyn Fn(&str, &mut Vec<CssRule<'i>>) -> usize) {
        let mut out = Vec::with_capacity(rules.len());
        for mut r in rules.drain(..) {
            let mut extra: Vec<CssRule<'i>> = Vec::new();
            match &mut r {
                CssRule::Style(sr) if *copies < SCOPED_MAX_COPIES => {
                    let d = &sr.declarations;
                    let mut used: Vec<usize> = Vec::new();
                    for p in d.declarations.iter().chain(d.important_declarations.iter()) {
                        for n in prop_var_names(p) { if let Some(v) = by_name.get(&n) { used.extend(v.iter().copied()); } }
                    }
                    used.sort(); used.dedup();
                    if !used.is_empty() {
                        let own = sr.selectors.to_css_string(PrinterOptions::default()).unwrap_or_default();
                        let parts: Vec<String> = split_top(&own).iter().map(|p| p.trim().to_string()).collect();
                        for di in used {
                            let df = &defs[di];
                            // the definer's base scope, then each @media variant (only what differs)
                            let mut scopes: Vec<(Option<String>, Vars<'i>)> = vec![(None, df.own.clone())];
                            for (q, mv) in &df.media {
                                let mut v = df.own.clone(); v.extend(mv.clone());
                                scopes.push((Some(q.to_css_string(PrinterOptions::default()).unwrap_or_default()), v));
                            }
                            let gscope = Scope { top: None, base };
                            let base_txt: Vec<Option<String>> = {
                                let s0 = Scope { top: Some(&scopes[0].1), base };
                                d.declarations.iter().map(|p| (false, p)).chain(d.important_declarations.iter().map(|p| (true, p)))
                                    .map(|(imp, p)| if uses_var(p) { resolve_one(p, s0).map(|m| prop_css(&m, imp)) } else { None }).collect()
                            };
                            for (si, (q, sv)) in scopes.iter().enumerate() {
                                if si > 0 && outer.is_some() { break; }   // no @media inside @media
                                let sc = Scope { top: Some(sv), base };
                                let mut text = String::new();
                                for (k, (imp, p)) in d.declarations.iter().map(|p| (false, p)).chain(d.important_declarations.iter().map(|p| (true, p))).enumerate() {
                                    if !uses_var(p) { continue; }
                                    let m = match resolve_one(p, sc) { Some(m) => prop_css(&m, imp), None => continue };
                                    let same = if si == 0 { resolve_one(p, gscope).map(|g| prop_css(&g, imp)) == Some(m.clone()) }
                                               else { base_txt[k].as_ref() == Some(&m) };
                                    if same { continue; }
                                    if !text.is_empty() { text.push(';'); }
                                    text.push_str(&m);
                                }
                                if text.is_empty() { continue; }
                                let mut sels = Vec::new();
                                for dpart in split_top(&df.sel) {
                                    let dp = dpart.trim();
                                    // a complex definer (`.scrim #nav`) is matched by its last
                                    // compound, and its ancestors go in front: `#nav` used with
                                    // `.scrim #nav{--bg:…}` is `.scrim #nav`, not `.scrim #nav #nav`
                                    // (apple.com's nav had no background and the page showed through)
                                    let st = last_compound_start(dp);
                                    let (pre, last) = if st > 0 && single_compound(&dp[st..]) && !dp[st..].is_empty() {
                                        (dp[..st].to_string(), &dp[st..])
                                    } else { (String::new(), dp) };
                                    let pre = if pre.trim().is_empty() { String::new() }
                                              else if pre.ends_with(' ') { pre } else { format!("{} ", pre) };
                                    for x in &parts {
                                        if !single_compound(last) {
                                            sels.push(format!("{} {}", dp, x));
                                            continue;
                                        }
                                        // the rule's selector already is the definer's (or ends in it)
                                        if !pre.is_empty() && (x.as_str() == dp || x.ends_with(&format!(" {}", dp)) || x.ends_with(&format!(">{}", dp))) {
                                            sels.push(x.clone()); continue;
                                        }
                                        // `.card .t` already sits in .card: the rule itself, scoped
                                        if has_compound(x, last) { sels.push(format!("{}{}", pre, x)); continue; }
                                        // same #id in both: the same element, so merge into that compound
                                        if let Some(m) = merge_on_shared(x, last) { sels.push(format!("{}{}", pre, m)); continue; }
                                        sels.push(format!("{} {}", dp, x));
                                        sels.push(format!("{}{}", pre, on_self(x, last)));
                                    }
                                }
                                let rule = format!("{}{{{}}}", sels.join(","), text);
                                let rule = match q { Some(q) => format!("@media {}{{{}}}", q, rule), None => rule };
                                *copies += emit(&rule, &mut extra);
                            }
                        }
                    }
                }
                CssRule::Media(m) => {
                    let q = m.query.to_css_string(PrinterOptions::default()).unwrap_or_default();
                    walk(&mut m.rules.0, base, defs, by_name, Some(q), copies, emit);
                }
                _ => {}
            }
            out.push(r);
            out.extend(extra);
        }
        *rules = out;
    }
    walk(rules, base, &defs, &by_name, None, &mut copies, &emit);
    copies
}

/// Layer 3: custom properties set at run time (a `style="--x:…"` attribute, React's
/// `style.setProperty('--x', …)`) can't be resolved here. The declarations that use a
/// name with no static value, the sheet's scoped definitions and the global values
/// they reference go out as a JSON table after RT_MARK; the shim hands it to the
/// page, and dom.js resolves and applies them against the live DOM.
/// {"r":[[selector,media,important,property,value]],"d":[[selector,media,name,value]],"g":{name:value}}
const RT_MARK: &str = "\n/*@@eslrt@@*/\n";
const RT_MAX_R: usize = 96 * 1024;
const RT_MAX_D: usize = 48 * 1024;

fn json_str(s: &str, out: &mut String) {
    out.push('"');
    for c in s.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' | '\t' => out.push(' '),
            '\u{2028}' => out.push_str("\\u2028"),
            '\u{2029}' => out.push_str("\\u2029"),
            c if (c as u32) < 0x20 => {}
            c => out.push(c),
        }
    }
    out.push('"');
}

/// "name:value" for a declaration, split
fn decl_parts(p: &Property, imp: bool) -> Option<(String, String)> {
    let t = prop_css(p, imp);
    let i = t.find(':')?;
    Some((t[..i].trim().to_string(), t[i + 1..].trim().to_string()))
}

fn tl_text(name: &str, tl: &TokenList) -> String {
    let p = Property::Custom(lightningcss::properties::custom::CustomProperty {
        name: lightningcss::properties::custom::CustomPropertyName::from(lightningcss::values::string::CowArcStr::from(name.to_string())),
        value: tl.clone(),
    });
    decl_parts(&p, false).map(|x| x.1).unwrap_or_default()
}

/// A media query as WebKit 534 (and the page's matchMedia) reads it: ranges, calc()
/// and rem lowered the way the sheet's own are.
fn legacy_media(q: &str) -> String {
    thread_local! { static MEMO: std::cell::RefCell<HashMap<String, String>> = std::cell::RefCell::new(HashMap::new()); }
    if q.is_empty() { return String::new(); }
    if let Some(v) = MEMO.with(|m| m.borrow().get(q).cloned()) { return v; }
    let css = format!("@media {}{{a{{color:red}}}}", q);
    let low = (|| -> Option<String> {
        let mut ss = StyleSheet::parse(&css, popts()).ok()?;
        ss.minify(MinifyOptions { targets: targets(), ..MinifyOptions::default() }).ok()?;
        let t = ss.to_css(PrinterOptions { minify: true, targets: targets(), ..PrinterOptions::default() }).ok()?.code;
        let t = text_passes(&t);
        let a = t.find("@media")? + 6;
        let e = t[a..].find('{')? + a;
        Some(t[a..e].trim().to_string())
    })().unwrap_or_else(|| q.to_string());
    MEMO.with(|m| m.borrow_mut().insert(q.to_string(), low.clone()));
    low
}

fn runtime_table<'i>(rules: &[CssRule<'i>], base: &Vars<'i>) -> String {
    // static scoped definitions; a bare 0 is a placeholder, so it doesn't count
    let mut defs: Vec<(String, String, String, String)> = Vec::new();
    let mut fixed: std::collections::HashSet<String> = std::collections::HashSet::new();
    fn walk_defs<'i>(rules: &[CssRule<'i>], media: &str, defs: &mut Vec<(String, String, String, String)>,
                     fixed: &mut std::collections::HashSet<String>) {
        for r in rules {
            match r {
                CssRule::Style(sr) => {
                    let n = sr.declarations.declarations.iter().filter(|p| dashed(p)).count();
                    if n == 0 { continue; }
                    let sel = match sr.selectors.to_css_string(PrinterOptions::default()) { Ok(s) => s, Err(_) => continue };
                    if is_global_selector(&sel, n) && media.is_empty() { continue; }
                    let sel = expand_prelude(&sel);
                    for p in sr.declarations.declarations.iter().chain(sr.declarations.important_declarations.iter()) {
                        if !dashed(p) { continue; }
                        if let Some((name, v)) = decl_parts(p, false) {
                            if v != "0" && v != "0px" { fixed.insert(name.clone()); }
                            defs.push((sel.clone(), media.to_string(), name, v));
                        }
                    }
                }
                CssRule::Media(m) => {
                    let q = m.query.to_css_string(PrinterOptions::default()).unwrap_or_default();
                    let q = legacy_media(&q);
                    let q = if media.is_empty() { q } else { format!("{} and {}", media, q) };
                    walk_defs(&m.rules.0, &q, defs, fixed);
                }
                CssRule::Supports(m) => walk_defs(&m.rules.0, media, defs, fixed),
                _ => {}
            }
        }
    }
    walk_defs(rules, "", &mut defs, &mut fixed);
    // declarations using a name with no static value
    let mut r = String::new();
    let mut refs: Vec<String> = Vec::new();
    fn walk_uses<'i>(rules: &[CssRule<'i>], media: &str, base: &Vars<'i>, fixed: &std::collections::HashSet<String>,
                     r: &mut String, refs: &mut Vec<String>) {
        for rule in rules {
            match rule {
                CssRule::Style(sr) => {
                    let mut sel: Option<String> = None;
                    for (imp, p) in sr.declarations.declarations.iter().map(|p| (false, p))
                        .chain(sr.declarations.important_declarations.iter().map(|p| (true, p))) {
                        if !uses_var(p) { continue; }
                        let names = prop_var_names(p);
                        if !names.iter().any(|n| !base.contains_key(n) && !fixed.contains(n)) { continue; }
                        if r.len() > RT_MAX_R { return; }
                        let s = sel.get_or_insert_with(|| expand_prelude(&sr.selectors.to_css_string(PrinterOptions::default()).unwrap_or_default()));
                        let (prop, val) = match decl_parts(p, false) { Some(x) => x, None => continue };
                        if !r.is_empty() { r.push(','); }
                        r.push('['); json_str(s, r); r.push(','); json_str(media, r);
                        r.push_str(if imp { ",1," } else { ",0," }); json_str(&prop, r); r.push(','); json_str(&val, r); r.push(']');
                        refs.extend(names);
                    }
                }
                CssRule::Media(m) => {
                    let q = m.query.to_css_string(PrinterOptions::default()).unwrap_or_default();
                    let q = legacy_media(&q);
                    let q = if media.is_empty() { q } else { format!("{} and {}", media, q) };
                    walk_uses(&m.rules.0, &q, base, fixed, r, refs);
                }
                CssRule::Supports(m) => walk_uses(&m.rules.0, media, base, fixed, r, refs),
                _ => {}
            }
        }
    }
    walk_uses(rules, "", base, &fixed, &mut r, &mut refs);
    if r.is_empty() && defs.is_empty() { return String::new(); }
    let mut d = String::new();
    for (sel, media, name, v) in &defs {
        if d.len() > RT_MAX_D { break; }
        if !d.is_empty() { d.push(','); }
        d.push('['); json_str(sel, &mut d); d.push(','); json_str(media, &mut d); d.push(',');
        json_str(name, &mut d); d.push(','); json_str(v, &mut d); d.push(']');
        let mut i = 0;
        while let Some(k) = v[i..].find("var(") { let a = i + k + 4; let e = v[a..].find(|c: char| c == ',' || c == ')').map(|x| a + x).unwrap_or(v.len()); refs.push(v[a..e].trim().to_string()); i = e; }
    }
    // globals referenced, transitively
    let mut g = String::new();
    let mut seen: std::collections::HashSet<String> = std::collections::HashSet::new();
    while let Some(n) = refs.pop() {
        if !seen.insert(n.clone()) { continue; }
        if let Some(tl) = base.get(&n) {
            if g.len() > RT_MAX_D { break; }
            if !g.is_empty() { g.push(','); }
            json_str(&n, &mut g); g.push(':'); json_str(&tl_text(&n, tl), &mut g);
            let mut more = Vec::new(); var_names(tl, &mut more); refs.extend(more);
        }
    }
    format!("{{\"r\":[{}],\"d\":[{}],\"g\":{{{}}}}}", r, d, g)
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
    // focus pseudo-classes WebKit 534 doesn't know, and which made it drop the whole
    // rule (GitHub's visually-hidden text showed): :not(:focus-within) and
    // :not(:focus-visible) are true nearly always, so they go; :focus-visible is :focus
    let prelude = &if prelude.contains(":focus-") {
        let mut p = prelude.replace(":not(:focus-within)", "").replace(":not(:focus-visible)", "")
            .replace(":focus-visible", ":focus");
        if p.trim().is_empty() || p.trim_end().ends_with(',') { p = prelude.to_string(); }
        p
    } else { prelude.to_string() };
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

/// The "reserve the bold width" trick (Primer's tabs, many menus):
/// `X::before{content:attr(data-content);display:block;height:0;visibility:hidden;font-weight:bold}`
/// stacks an invisible bold copy under the label so the label doesn't move when it
/// turns bold. In WebKit 534 an inline host lays the block pseudo out beside the text
/// instead, doubling every label's width. The host gets display:inline-block, which
/// stacks them again.
fn reserve_host(sel: &str, body: &str) -> Option<String> {
    let has = |d: &str| split_decls(body).iter().any(|x| x.trim() == d);
    if !(has("display:block") && has("height:0") && has("visibility:hidden") && body.contains("content:attr(")) { return None; }
    let mut hosts = Vec::new();
    for part in split_top(sel) {
        let p = part.trim();
        let h = p.strip_suffix("::before").or_else(|| p.strip_suffix(":before"))
            .or_else(|| p.strip_suffix("::after")).or_else(|| p.strip_suffix(":after"))?;
        if h.is_empty() || h.ends_with(' ') || h.ends_with('>') { return None; }
        hosts.push(h.to_string());
    }
    Some(format!("{}{{display:inline-block}}", hosts.join(",")))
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
    // overflow: clip (and overflow-x/-y) is newer than WebKit 534, which drops the
    // declaration and leaves the box overflowing: a clipped hero image then widened
    // apple.com to 4067 px. hidden clips the same (it also makes a scroll container,
    // which only matters to script scrolling and sticky children).
    let body = &if body.contains("clip") {
        split_decls(body).into_iter().map(|d| {
            let t = d.trim();
            match t.split_once(':') {
                Some((n, v)) if (n == "overflow" || n == "overflow-x" || n == "overflow-y")
                    && v.split(|c: char| c == ' ' || c == '!').any(|w| w == "clip") => {
                    let imp = if v.ends_with("!important") { "!important" } else { "" };
                    let vals: Vec<&str> = v.trim_end_matches("!important").split_whitespace()
                        .map(|w| if w == "clip" { "hidden" } else { w }).collect();
                    format!("{}:{}{}", n, vals.join(" "), imp)
                }
                _ => d.to_string(),
            }
        }).collect::<Vec<_>>().join(";")
    } else { body.to_string() };
    // clip-path that hides everything (visually-hidden / sr-only text: inset(50%),
    // rect(0 0 0 0)) is unknown to WebKit 534, so the hidden text showed ("Fork 3 (3)").
    // The old clip property does the same for the absolutely positioned boxes these are.
    let body = &if body.contains("clip-path:") && !body.contains("clip:rect") {
        let hides = split_decls(body).iter().any(|d| {
            let d = d.trim().trim_end_matches("!important");
            matches!(d, "clip-path:inset(50%)" | "clip-path:inset(100%)" | "clip-path:rect(0 0 0 0)"
                | "clip-path:rect(0,0,0,0)" | "clip-path:rect(0px 0px 0px 0px)" | "clip-path:polygon(0 0,0 0,0 0)"
                | "clip-path:polygon(0px 0px,0px 0px,0px 0px)")
        });
        if hides { format!("{};clip:rect(0,0,0,0)", body) } else { body.to_string() }
    } else { body.to_string() };
    // an inset box-shadow on a rounded box makes WebKit 534 paint an opaque copy of the
    // box about twice its width to the right (the shadow is drawn from a shape moved out
    // of the clip, and here the clip doesn't hold): GitHub's file search box left a black
    // bar over the About heading. The radius may come from another rule, so inset
    // layers go everywhere; the outer ones stay.
    let body = &if body.contains("inset") && body.contains("box-shadow:") {
        split_decls(body).into_iter().map(|d| match d.trim().split_once(':') {
            Some((n, v)) if n == "box-shadow" || n == "-webkit-box-shadow" => {
                let imp = if v.ends_with("!important") { "!important" } else { "" };
                format!("{}:{}{}", n, no_inset(v.trim_end_matches("!important")), imp)
            }
            _ => d.to_string(),
        }).collect::<Vec<_>>().join(";")
    } else { body.to_string() };
    // display:contents is unknown to WebKit 534 (the element stays a block: Apple's
    // desktop menu stacked its links in a column). The rule gets a marker dom.js reads,
    // -webkit-marquee-style:alternate (it only acts on overflow:-webkit-marquee
    // elements); in a sheet that has any, other display rules reset it to scroll.
    let body = &if body.contains("display:") && SHEET_HAS_CONTENTS.with(|f| f.get()) {
        let d = split_decls(body).into_iter().map(|d| d.trim()).filter(|d| d.starts_with("display:")).last();
        match d {
            Some(d) => {
                let imp = if d.ends_with("!important") { "!important" } else { "" };
                let v = if d.trim_end_matches("!important") == "display:contents" { "alternate" } else { "scroll" };
                format!("{};-webkit-marquee-style:{}{}", body, v, imp)
            }
            None => body.to_string(),
        }
    } else { body.to_string() };
    // flex-basis has no 2009 equivalent and getComputedStyle doesn't report it, so the
    // basis travels as -webkit-marquee-increment (inert outside marquees; its default,
    // 6px = medium, stands for auto). dom.js reads it to decide whether a wrapping row's
    // items fit on one line (Primer's ContentWrapper: flex:1 1 0 next to the sidebar).
    let body = &match flex_basis(body) {
        Some((b, imp)) => format!("{};-webkit-marquee-increment:{}{}", body, b, imp),
        None => body.to_string(),
    };
    // the wrapping declaration, if any: flex-wrap:wrap|wrap-reverse, or a flex-flow with wrap
    let wrap = split_decls(body).into_iter().map(|d| d.trim()).find(|d| {
        let (n, v) = match d.split_once(':') { Some(x) => x, None => return false };
        (n == "flex-wrap" || n == "flex-flow") && v.split(|c: char| c == ' ' || c == '!').any(|t| t == "wrap" || t == "wrap-reverse")
    });
    let wrap = match wrap { Some(w) => w, None => return body.to_string() };
    let marker = if wrap.ends_with("!important") { "-webkit-box-lines:multiple!important" } else { "-webkit-box-lines:multiple" };
    let mut v: Vec<&str> = split_decls(body).into_iter()
        .filter(|d| { let d = d.trim(); !(d == "display:-webkit-box" || d == "display:-webkit-inline-box"
            // container properties go; the element's own as an item of its parent stay
            // (GitHub's tab list: flex-grow:1 with wrap shrank to 706px and hid Insights)
            // orient stays: inert on the block this becomes, and it tells dom.js a
            // column apart from a row
            || (d.starts_with("-webkit-box-") && !d.starts_with("-webkit-box-flex") && !d.starts_with("-webkit-box-ordinal-group")
                && !d.starts_with("-webkit-box-orient"))) })
        .collect();
    v.push(marker);
    v.join(";")
}

/// A box-shadow value without its inset layers (`none` when nothing is left).
fn no_inset(v: &str) -> String {
    let keep: Vec<&str> = split_top(v).into_iter().map(|l| l.trim())
        .filter(|l| !l.split_whitespace().any(|w| w == "inset")).collect();
    if keep.is_empty() { "none".to_string() } else { keep.join(",") }
}

/// The flex-basis a block sets (last `flex-basis` or `flex` shorthand), as the marker
/// value: a px or % length, `0px`, or `medium` for auto/content. None when unset or
/// not a plain length (calc() is folded before this runs).
fn flex_basis(body: &str) -> Option<(String, &'static str)> {
    let d = split_decls(body).into_iter().map(|d| d.trim())
        .filter(|d| d.starts_with("flex:") || d.starts_with("flex-basis:")).last()?;
    let imp = if d.ends_with("!important") { "!important" } else { "" };
    let (n, v) = d.trim_end_matches("!important").split_once(':')?;
    let toks: Vec<&str> = v.split_whitespace().collect();
    let is_num = |t: &str| t.parse::<f64>().is_ok();
    let basis = if n == "flex-basis" {
        *toks.first()?
    } else {
        match toks.as_slice() {
            [t] if *t == "none" || *t == "auto" || *t == "initial" => "auto",
            [t] if is_num(t) => "0",
            [t] => t,
            [a, b] if is_num(a) && is_num(b) => "0",
            [_, b] => b,
            [_, _, c] => c,
            _ => return None,
        }
    };
    let out = match basis {
        "auto" | "content" => "medium".to_string(),
        "0" | "0%" => "0px".to_string(),
        b if (b.ends_with("px") || b.ends_with('%')) && b.trim_end_matches(|c| c == 'p' || c == 'x' || c == '%').parse::<f64>().is_ok() => b.to_string(),
        _ => return None,
    };
    Some((out, imp))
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
/// rem and em in a media query mean the initial font size, 16px, always; WebKit 534
/// evaluates neither there (GitHub: `(width>=63.25rem)` never matched, so its
/// mobile-only header parts showed on the TouchPad).
fn media_px(p: &str) -> String { media_calc(&media_px_units(p)) }

/// calc() of px values joined by + and - (GitHub: `max-width:calc(768px - .02px)`),
/// which 534 can't evaluate in a media query: folded to one px value.
fn media_calc(p: &str) -> String {
    let mut out = String::with_capacity(p.len());
    let mut rest = p;
    while let Some(i) = rest.find("calc(") {
        out.push_str(&rest[..i]);
        let body_start = i + 5;
        let end = match rest[body_start..].find(')') { Some(e) => body_start + e, None => { out.push_str(&rest[i..]); return out; } };
        let body = &rest[body_start..end];
        let mut total = 0f64; let mut sign = 1f64; let mut ok = !body.contains('(');
        for tok in body.split_whitespace() {
            match tok {
                "+" => sign = 1.0,
                "-" => sign = -1.0,
                t => match t.strip_suffix("px").and_then(|n| n.parse::<f64>().ok()) {
                    Some(v) => { total += sign * v; sign = 1.0; }
                    None => { ok = false; break; }
                },
            }
        }
        if ok {
            let t = if (total - total.round()).abs() < 1e-6 { format!("{}", total.round() as i64) } else { format!("{:.2}", total).trim_end_matches('0').trim_end_matches('.').to_string() };
            out.push_str(&t); out.push_str("px");
        } else { out.push_str(&rest[i..=end]); }
        rest = &rest[end + 1..];
    }
    out.push_str(rest);
    out
}

fn media_px_units(p: &str) -> String {
    let b = p.as_bytes();
    let mut out = String::with_capacity(p.len());
    let mut i = 0;
    while i < b.len() {
        let c = b[i];
        let starts_num = (c.is_ascii_digit() || (c == b'.' && i + 1 < b.len() && b[i + 1].is_ascii_digit()))
            && (i == 0 || !(b[i - 1].is_ascii_alphanumeric() || b[i - 1] == b'-' || b[i - 1] == b'_'));
        if starts_num {
            let mut j = i;
            while j < b.len() && (b[j].is_ascii_digit() || b[j] == b'.') { j += 1; }
            let unit_len = if p[j..].starts_with("rem") { 3 } else if p[j..].starts_with("em") { 2 } else { 0 };
            let after = j + unit_len;
            if unit_len > 0 && (after >= b.len() || !b[after].is_ascii_alphanumeric()) {
                if let Ok(v) = p[i..j].parse::<f64>() {
                    let px = v * 16.0;
                    let t = if (px - px.round()).abs() < 1e-6 { format!("{}", px.round() as i64) } else { format!("{:.2}", px).trim_end_matches('0').trim_end_matches('.').to_string() };
                    out.push_str(&t); out.push_str("px");
                    i = after; continue;
                }
            }
            out.push_str(&p[i..j]); i = j; continue;
        }
        out.push(c as char); i += 1;
    }
    out
}

thread_local! { static SHEET_HAS_CONTENTS: std::cell::Cell<bool> = std::cell::Cell::new(false); }

fn text_passes(css: &str) -> String {
    SHEET_HAS_CONTENTS.with(|f| f.set(css.contains("display:contents")));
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
                    if p.starts_with("@media") && (p.contains("rem") || p.contains("em)") || p.contains("calc(")) {
                        out.push_str(&media_px(prelude));
                    } else { out.push_str(prelude); }
                    out.push('{'); stack.push(holds_rules);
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
                    let fixed = fix_block(&sel, body);
                    let rule = format!("{}{{{}}}", sel, fixed);
                    if rule != last_rule {
                        out.push_str(&rule);
                        if let Some(host) = reserve_host(&sel, &fixed) { out.push_str(&host); }
                        last_rule = rule;
                    }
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
    // this sheet's dark island, exported with the globals; else one from the context
    let own_isl = collect_island(&ss.rules.0);
    if let Some((isel, iv)) = &own_isl {
        let mut names: Vec<&String> = iv.keys().collect();
        names.sort();
        for n in names {
            let p = Property::Custom(lightningcss::properties::custom::CustomProperty {
                name: lightningcss::properties::custom::CustomPropertyName::from(lightningcss::values::string::CowArcStr::from(format!("{}{}", ISLAND_PREFIX, n))),
                value: iv[n].clone(),
            });
            if let Ok(t) = p.to_css_string(false, PrinterOptions { minify: true, ..PrinterOptions::default() }) {
                if !mine.is_empty() { mine.push(';'); }
                mine.push_str(&t);
            }
        }
        if !mine.is_empty() { mine.push(';'); }
        mine.push_str(&format!("{}:\"{}\"", ISLAND_SEL, isel.replace('"', "'")));
    }
    if !mine.is_empty() { mine = format!(":root{{{}}}", mine); }
    let _ = before;
    // the context's island values, then this sheet's own on top
    let ctx_isl: Option<(String, Vars)> = (|| {
        let tl = vars.get(ISLAND_SEL)?.clone();
        let p = Property::Custom(lightningcss::properties::custom::CustomProperty {
            name: lightningcss::properties::custom::CustomPropertyName::from(lightningcss::values::string::CowArcStr::from(ISLAND_SEL.to_string())),
            value: tl,
        });
        let t = prop_css(&p, false);
        let sel = t.splitn(2, ':').nth(1)?.trim().trim_matches('"').trim_matches('\'').to_string();
        let mut iv: Vars = HashMap::new();
        for (k, v) in vars.iter() { if let Some(n) = k.strip_prefix(ISLAND_PREFIX) { iv.insert(n.to_string(), v.clone()); } }
        if sel.is_empty() || iv.is_empty() { None } else { Some((sel, iv)) }
    })();
    let island: Option<(String, Vars)> = match (ctx_isl, own_isl) {
        (Some((_, mut cv)), Some((osel, ov))) => { cv.extend(ov); Some((osel, cv)) }
        (c, o) => o.or(c),
    };
    let icopies = match &island { Some((isel, iv)) => island_copies(&mut ss.rules.0, &vars, iv, isel), None => 0 };
    let scopies = if std::env::var_os("ESL_NOSCOPED").is_some() { 0 } else { scoped_copies(&mut ss.rules.0, &vars, src.len()) };
    let rt = if std::env::var_os("ESL_NORT").is_some() { String::new() } else { runtime_table(&ss.rules.0, &vars) };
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
    if !rt.is_empty() && rt.contains("[[") { out.push_str(RT_MARK); out.push_str(&rt); }
    if std::env::var_os("ESL_VERBOSE").is_some() {
        eprintln!("vars: {} known, {} resolved, {} dropped, {} media copies, {} island copies, {} scoped copies; {} -> {} bytes", vars.len(), vp.resolved, vp.dropped, mcopies, icopies, scopies, src.len(), out.len());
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
