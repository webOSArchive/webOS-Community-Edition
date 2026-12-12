// audit.js <name>...: how many declarations/rules use CSS WebKit 534.6 doesn't know
const fs = require('fs'), path = require('path'), postcss = require('postcss');
const checks = {
  'var()': d => /var\(--/.test(d.value),
  'custom prop defs': d => d.prop.startsWith('--'),
  'display:flex': d => d.prop === 'display' && /(^|\s)(inline-)?flex/.test(d.value),
  'flex-* / align/justify': d => /^(flex|flex-direction|flex-wrap|flex-flow|flex-grow|flex-shrink|flex-basis|align-items|align-self|align-content|justify-content|order)$/.test(d.prop),
  'display:grid + grid-*': d => (d.prop === 'display' && /grid/.test(d.value)) || /^grid/.test(d.prop),
  'gap': d => /^(gap|row-gap|column-gap)$/.test(d.prop),
  'calc/min/max/clamp': d => /(calc|min|max|clamp)\(/.test(d.value),
  'modern color': d => /(#[0-9a-f]{8}\b|#[0-9a-f]{4}\b|rgba?\([^,)]*\s[^,)]*\)|hsla?\(|oklch|oklab|lab\(|lch\(|color-mix)/i.test(d.value),
  'logical props': d => /(inline|block)(-start|-end)?$|^inset/.test(d.prop),
  'vw/vh/rem units': d => /\d(vw|vh|vmin|vmax|dvh|svh)\b/.test(d.value),
  'aspect-ratio/object-fit/sticky': d => /^(aspect-ratio|object-fit)$/.test(d.prop) || (d.prop === 'position' && d.value === 'sticky'),
  'transform/transition (unprefixed)': d => /^(transform|transition|animation)/.test(d.prop),
};
for (const name of process.argv.slice(2)) {
  const dir = path.join(__dirname, '..', name), meta = JSON.parse(fs.readFileSync(path.join(dir, 'css.json')));
  const c = {}; let decls = 0, rules = 0, nested = 0, atrules = {}, sel = { ':is/:where/:has': 0, ':not(complex)': 0 };
  for (const s of meta.css) {
    let root; try { root = postcss.parse(fs.readFileSync(path.join(dir, s.f), 'utf8')); } catch (e) { continue; }
    root.walkDecls(d => { decls++; for (const k in checks) if (checks[k](d)) c[k] = (c[k] || 0) + 1; });
    root.walkRules(r => { rules++; if (r.parent && r.parent.type === 'rule') nested++; if (/:(is|where|has)\(/.test(r.selector)) sel[':is/:where/:has']++; });
    root.walkAtRules(a => { atrules[a.name] = (atrules[a.name] || 0) + 1; });
  }
  console.log(`\n== ${name}: ${decls} declarations, ${rules} rules (${nested} nested)`);
  for (const k in checks) console.log(`  ${k.padEnd(34)} ${c[k] || 0}`);
  console.log(`  selectors :is/:where/:has          ${sel[':is/:where/:has']}`);
  console.log('  at-rules', JSON.stringify(atrules));
}
