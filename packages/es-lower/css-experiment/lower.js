// lower.js: CSS -> CSS that WebKit 534.6 understands, as far as it can be done ahead of time.
const postcss = require('postcss');
const presetEnv = require('postcss-preset-env');
const autoprefixer = require('autoprefixer');
const calc = require('postcss-calc');
const TARGET = ['safari 5', 'ios 4'];

// var(): resolve against custom properties declared on global selectors (:root, html,
// body, *), across ALL of the page's stylesheets, iterating for var-in-var chains.
const GLOBAL = /^(:root|html|body|\*|:host)(\s*,\s*(:root|html|body|\*|:host))*$/;
// rootEls: [{tag, id, classes}] for <html> and <body>; a simple selector matching one
// of them is global for this page (theme classes on <html>, as vanilla-extract does).
function matchesRoot(sel, rootEls) {
  return sel.split(',').map(x => x.trim()).some(one => {
    if (GLOBAL.test(one)) return true;
    const m = one.match(/^([a-z]*)((?:[.#][\w-]+)*)$/i); if (!m) return false;
    return rootEls.some(e => (!m[1] || m[1] === e.tag) && (m[2].match(/[.#][\w-]+/g) || []).every(t => t[0] === '.' ? e.classes.includes(t.slice(1)) : e.id === t.slice(1)));
  });
}
function collectVars(roots, rootEls) {
  const v = {};
  for (const r of roots) r.walkRules(rule => {
    if (rule.parent.type !== 'root' || !matchesRoot(rule.selector, rootEls)) return;
    rule.walkDecls(/^--/, d => { v[d.prop] = d.value.trim(); });
  });
  return v;
}
function subst(value, vars, depth = 0) {
  if (depth > 12 || value.indexOf('var(') < 0) return value;
  let out = '', i = 0;
  while (i < value.length) {
    const j = value.indexOf('var(', i); if (j < 0) { out += value.slice(i); break; }
    out += value.slice(i, j);
    let k = j + 4, lvl = 1; while (k < value.length && lvl) { if (value[k] === '(') lvl++; else if (value[k] === ')') lvl--; k++; }
    const inner = value.slice(j + 4, k - 1), comma = inner.indexOf(',');
    const name = (comma < 0 ? inner : inner.slice(0, comma)).trim(), fb = comma < 0 ? null : inner.slice(comma + 1).trim();
    const val = vars[name] != null ? vars[name] : fb;
    if (val == null) return null;                 // unresolvable: drop the declaration
    out += subst(val, vars, depth + 1); i = k;
  }
  return out.indexOf('var(') >= 0 ? subst(out, vars, depth + 1) : out;
}
const resolveVars = vars => ({ postcssPlugin: 'resolve-vars', Declaration(d) {
  if (d.prop.startsWith('--')) { d.remove(); return; }
  if (d.value.indexOf('var(') < 0) return;
  const v = subst(d.value, vars); if (v == null) d.remove(); else d.value = v;
}});
// Things this engine can't use at all: drop them so they don't cost parse time.
const dropUseless = { postcssPlugin: 'drop-useless', AtRule: { container: a => a.remove(), layer: a => { if (a.nodes) a.replaceWith(a.nodes); else a.remove(); }, property: a => a.remove() } };
// gap on a flex container -> margins on children is not safe in general; leave it.
async function lowerAll(cssTexts, rootEls = []) {
  const roots = cssTexts.map(t => { try { return postcss.parse(t); } catch (e) { return postcss.parse(''); } });
  const vars = collectVars(roots, rootEls);
  const noVars = process.env.NO_VARS, noFlex = process.env.NO_FLEX;
  const proc = postcss([dropUseless, ...(noVars ? [] : [resolveVars(vars)]),
    presetEnv({ stage: 0, browsers: TARGET, preserve: false, autoprefixer: noFlex ? false : { flexbox: true, grid: false }, features: { 'custom-properties': false } }),
    calc({ warnWhenCannotResolve: false }), autoprefixer({ overrideBrowserslist: TARGET, flexbox: noFlex ? false : true, grid: false })]);
  const out = [];
  for (const r of roots) { try { out.push((await proc.process(r, { from: undefined })).css); } catch (e) { out.push(r.toString()); } }
  return { out, nvars: Object.keys(vars).length };
}
module.exports = { lowerAll };
