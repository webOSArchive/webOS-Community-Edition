// fetch.js <name> <url>: page HTML + every stylesheet (link + inline) into ../<name>/
const fs = require('fs'), path = require('path'), { parse } = require('node-html-parser');
const UA = 'Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0';
(async () => {
  const [name, url] = process.argv.slice(2), dir = path.join(__dirname, '..', name);
  fs.mkdirSync(dir, { recursive: true });
  const html = await (await fetch(url, { headers: { 'User-Agent': UA } })).text();
  fs.writeFileSync(path.join(dir, 'page.html'), html);
  const root = parse(html);
  const links = root.querySelectorAll('link[rel~=stylesheet], link[as=style]');
  let i = 0, css = [];
  for (const l of links) {
    const href = new URL(l.getAttribute('href'), url).href;
    const r = await fetch(href, { headers: { 'User-Agent': UA } });
    const t = await r.text(); const f = `s${i++}.css`;
    fs.writeFileSync(path.join(dir, f), t); css.push({ f, href, bytes: t.length });
  }
  root.querySelectorAll('style').forEach((s, j) => { const f = `inline${j}.css`; fs.writeFileSync(path.join(dir, f), s.innerHTML); css.push({ f, inline: true, bytes: s.innerHTML.length }); });
  fs.writeFileSync(path.join(dir, 'css.json'), JSON.stringify({ url, css }, null, 1));
  console.log(name, html.length, 'bytes html,', css.length, 'stylesheets,', css.reduce((a, c) => a + c.bytes, 0), 'bytes css');
})();
