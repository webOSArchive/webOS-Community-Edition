// Builds polyfill.js: a curated core-js (target: Chrome 9 = V8 2.5), whatwg-fetch,
// fixes.js (V8 2.5 bugs, RegExp u) and dom.js, minified as ES5 and checked to parse as ES5.
const fs = require('fs'), path = require('path');
const builder = require('core-js-builder'), terser = require('terser'), acorn = require('acorn');
const modules = JSON.parse(fs.readFileSync(path.join(__dirname, 'core-js-modules.json'), 'utf8'));
(async () => {
  const cj = await builder({ modules, targets: { chrome: '9' }, format: 'bundle' });
  const fetch = fs.readFileSync(require.resolve('whatwg-fetch/dist/fetch.umd.js'), 'utf8');
  const fixes = fs.readFileSync(path.join(__dirname, 'fixes.js'), 'utf8');
  const dom = fs.readFileSync(path.join(__dirname, 'dom.js'), 'utf8');
  const ce = fs.readFileSync(require.resolve('@webcomponents/custom-elements/custom-elements.min.js'), 'utf8');
  // Each part runs on its own: one that throws must not take the rest down, and
  // its error is rethrown asynchronously so the shim's log records it with a stack.
  const part = (name, code) => 'try{\n' + code + '\n}catch(e){(function(e){setTimeout(function(){throw new Error("eslower polyfill part ' + name + ': "+e+" "+(e&&e.stack||""))},0)})(e)}';
  const src = [part('core-js', cj), part('fetch', fetch), part('fixes', fixes), part('dom', dom),
               part('custom-elements', 'if(!window.customElements){(function(){' +
                 // The shim may run this at page start, before <html> exists, and the
                 // polyfill reads document.documentElement as it installs: wait for it.
                 'var go=function(){' + ce + '};' +
                 'if(document.documentElement)go();else{var h=function(){if(!document.documentElement)return;' +
                 'document.removeEventListener("DOMNodeInserted",h,true);document.removeEventListener("readystatechange",h,true);go();};' +
                 'document.addEventListener("DOMNodeInserted",h,true);document.addEventListener("readystatechange",h,true);}' +
                 '})()}')].join('\n;');
  // Once per global, whatever the shim's flag says: core-js re-run over itself throws
  // "Cannot redefine property" (seen on BBC and The Verge).
  const guarded = '(function(){if(this.__eslPolyDone)return;this.__eslPolyDone=1;\n' + src + '\n}).call(this);';
  const out = await terser.minify(guarded, { ecma: 5, compress: { passes: 1 }, mangle: true, output: { comments: false } });
  acorn.parse(out.code, { ecmaVersion: 5 });
  fs.writeFileSync(path.join(__dirname, 'polyfill.js'), out.code);
  console.log('polyfill.js', out.code.length, 'bytes, parses as ES5');
})().catch(e => { console.error(e); process.exit(1); });
