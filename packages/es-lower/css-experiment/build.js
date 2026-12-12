// build.js <name>: page-orig.html and page-low.html, identical except for CSS.
const fs = require('fs'), path = require('path'), { parse } = require('node-html-parser'), { lowerAll } = require('./lower');
const DEV = '/media/internal/cssexp'; const TAG = process.env.TAG || 'low';
(async () => {
  const name = process.argv[2], dir = path.join(__dirname, '..', name);
  const meta = JSON.parse(fs.readFileSync(path.join(dir, 'css.json'))), base = meta.url;
  // absolute url() so moving the CSS doesn't break fonts/images; same in both variants
  const absUrls = (css, from) => css.replace(/url\(\s*(['"]?)([^'")]+)\1\s*\)/g, (m, q, u) => /^(data:|https?:|#)/.test(u) ? m : `url("${new URL(u, from).href}")`);
  const srcs = meta.css.map(c => absUrls(fs.readFileSync(path.join(dir, c.f), 'utf8'), c.href || base));
  const pg = parse(fs.readFileSync(path.join(dir, 'page.html'), 'utf8'));
  const rootEls = ['html', 'body'].map(t => { const e = pg.querySelector(t); return { tag: t, id: e && e.getAttribute('id') || '', classes: (e && e.getAttribute('class') || '').split(/\s+/).filter(Boolean) }; });
  const { out, nvars } = await lowerAll(srcs, rootEls);
  meta.css.forEach((c, i) => { fs.writeFileSync(path.join(dir, c.f.replace('.css', '.orig.css')), srcs[i]); fs.writeFileSync(path.join(dir, c.f.replace('.css', '.' + TAG + '.css')), out[i]); });
  for (const variant of ['orig', TAG]) {
    const root = parse(fs.readFileSync(path.join(dir, 'page.html'), 'utf8'), { comment: true });
    const head = root.querySelector('head');
    head.insertAdjacentHTML('afterbegin', `<base href="${base}">`);
    let li = 0, si = 0;
    const byHref = {}; meta.css.filter(c => !c.inline).forEach(c => byHref[c.href] = c.f);
    root.querySelectorAll('link').forEach(l => {
      const rel = (l.getAttribute('rel') || ''), href = l.getAttribute('href'); if (!href) return;
      const f = byHref[new URL(href, base).href]; if (!f) return;
      if (/stylesheet/.test(rel)) l.setAttribute('href', `file://${DEV}/${name}/${f.replace('.css', '.' + variant + '.css')}`);
      else l.remove();                                    // preload: nothing to style
    });
    root.querySelectorAll('style').forEach((s, j) => { const f = `inline${j}.css`; s.set_content(fs.readFileSync(path.join(dir, f.replace('.css', '.' + variant + '.css')), 'utf8')); });
    fs.writeFileSync(path.join(dir, `page-${variant}.html`), root.toString());
  }
  const sz = v => meta.css.reduce((a, c) => a + fs.statSync(path.join(dir, c.f.replace('.css', '.' + v + '.css'))).size, 0);
  if (0) console.log(`${name}: ${nvars} global custom properties; css ${sz('orig')} -> ${sz('low')} bytes`);
})();
