# es-lower: modern JavaScript and CSS for the TouchPad browser

Status: **packaged, not baked** (2026-12-12). `build/full-ce/bake.py` has the tier
("es-lower"); the OTA plan is [Docs/ES-LOWER-OTA-PLAN.md](../../Docs/ES-LOWER-OTA-PLAN.md).

The TouchPad browser's engine is WebKit 534.6 with **V8 2.5.9** (`libv8.so`, Palm
build 2.5.9.22-9): ES5 only. Most of the web now ships ES2015+ syntax, which V8 2.5
can't parse, and one parse error throws out a whole script file. Polyfills can't fix
syntax. es-lower does, on the device, with no proxy:

```
page script ──> v8::Script::Compile (interposed by eslshim.so in BrowserServer)
                  │ compiles? ── yes ──> done (ES5 pages pay nothing)
                  │ SyntaxError
                  v
                cache hit (SHA-256 of the source)? ── yes ──> compile the cached ES5
                  │ no
                  v
                eslower (SWC, static ARM binary) lowers it to ES5 ──> cache ──> compile
```

Once per page context, before the page's first script, the shim also runs
`polyfill.js` (core-js subset, fetch, typed arrays, DOM shims): lowered code needs
`Promise`, `Map`, `WeakMap`, `Symbol` and the like, and so do many ES5 sites.

The same shim lowers **stylesheets** (see "CSS" below): every `<link>`, `<style>` and
`@import` goes through `csslower` before WebKit parses it, cached the same way.

## Pieces

| Dir | What | Build |
|---|---|---|
| `lower/` | `eslower`: stdin → ES5 on stdout. SWC with helpers inlined, whitespace-minified, plus two V8 2.5 fixes (below) | `lower/build.sh [--host]` (Docker; a static musl armhf binary, so the 2.6.35 kernel runs it and the device glibc 2.8 doesn't matter) |
| `shim/` | `eslshim.so`: the `LD_PRELOAD` interposer for BrowserServer | `shim/build.sh` (Palm PDK gcc 4.3.3, Palm's v8.h from `lunace-build/staging`) |
| `polyfill/` | `polyfill.js` builder: `core-js-modules.json` (target Chrome 9 = V8 2.5), whatwg-fetch, `dom.js` | `npm i && node build.js` in `polyfill/`; the build checks the result parses as ES5 |
| `package/` | `make-seed.sh OUTDIR` (the rootfs part: shim, xz seed, job), `seed.sh` (the boot job's body), `ce-eslower-seed.job` | |
| `prebuilt/` | `make-seed.sh`'s output, committed: what the bake copies | |
| `tools/` | `install-dev.sh <nduid> [--remove]`: dev install/uninstall over novacom, laid out exactly as the image ships it. `sites.sh`: A/B a list of URLs with the shim off/on (screenshots + log). `v8check`: compiles files with the device's own `libv8.so` and prints line:column of any SyntaxError; the only trustworthy "does V8 2.5 parse this" test | `v8check`: see the comment in `v8check.cc` |
| `csslower/` | `csslower`: stylesheet on stdin → CSS WebKit 534 can use (Lightning CSS plus text passes, below). `tests/run.sh`: golden cases | `csslower/build.sh [--host]` (same Docker image as eslower; 4 MB) |
| `css-experiment/` | the offline experiment that came first: how much CSS lowering helps real sites (results in its README) | |
| `POLYFILLS.md` | table of everything polyfill.js adds | |
| `tests/` | `syntax-and-apis.html` (30 checks), `corpus.html` (35 popular libraries), `fetch-corpus.sh` (downloads them), `sites.txt` (the 20-site A/B list) | |

## Trying it

```
lower/build.sh && shim/build.sh && (cd polyfill && npm i && node build.js)
tools/install-dev.sh <nduid>            # --remove undoes it (stock upstart job, files, cache)
tests/fetch-corpus.sh /tmp/corpus       # then copy to /media/internal and open the pages
```

Dev units only: it remounts `/` and edits `/etc/event.d/browserserver`.

## Where it lives on the device

| Path | What | Size |
|---|---|---|
| `/usr/lib/eslshim.so` | the shim, in BrowserServer's `LD_PRELOAD` | 43 KB |
| `/usr/palm/eslower/seed/` | eslower, csslower and polyfill.js, xz-compressed for the device's `/usr/bin/xz` (xz-embedded's mini decoder: stdin only, CRC32, 1 MiB dictionary), plus MD5SUMS and VERSION | 3.6 MB |
| `/usr/palm/eslower/seed.sh`, `/etc/event.d/ce-eslower-seed` | every boot: unpack the seed into cryptofs unless the copy there is current (a 50 ms check). Waits for cryptofs to accept a write, verifies MD5SUMS before writing VERSION, logs to `/var/log/ce-eslower-seed.log` | |
| `/media/cryptofs/eslower/` | `eslower` (9 MB), `csslower` (3 MB), `polyfill.js`, `cache/` (48 MB cap), `eslower.log` (128 KB, rotated) | ~12 MB + cache |

A fresh flash, a Full Erase (which wipes cryptofs) and an OTA all end the same way:
the next boot unpacks the seed (~40 s after cryptofs is writable). Until then, and
whenever cryptofs is away (USB drive mode), the shim passes everything through and
records nothing as failed. Switches, all in `/media/cryptofs/eslower`: `off` (pass
everything through), `cssoff` (stylesheets only), `debug` (when BrowserServer starts:
also log uncaught page errors with stack traces).

The helpers are built `opt-level = "s"`: eslower went from 15.8 MB to 9.0 MB with the
same output and speed (5.9 s vs 5.8 s for a 760 KB script on the device); `"z"` was
7.6 MB but 30% slower.

## Results (2026-12-12, TouchPad on CE 3.2.0)

| Test | Stock browser | With es-lower |
|---|---|---|
| Parse: 37 library bundles through the device V8 | 17 fail to parse | 37/37 parse |
| Run: `corpus.html`, 35 libraries | 14 pass | **32 pass** |
| `syntax-and-apis.html`: arrows, classes + private fields, destructuring, spread, `?.`/`??`, generators, async/await, block scoping; Promise, fetch, Map, URLSearchParams, classList, dataset, MutationObserver, custom elements, d3 v7 | most fail | 30/30 |

Still failing in the corpus: Vue 3 (Proxy), math.js (stack overflow at run time, after
lowering), luxon (needs `Intl`). Alpine 3 passes init, but its reactivity is Proxy-based.

Lowering cost on the device (SWC, first visit only, then cached): about 4.5 s per MB,
5–25 MB peak RSS. alpine 45 KB 0.4 s, vue3 158 KB 1.0 s, d3 280 KB 1.9 s, three.js
670 KB 2.9 s.

**Real sites**: 20 sites, A/B with `tools/sites.sh`. Pages that were blank stay
blank, and pages that worked keep working. The script errors that es-lower fixed
(BBC: 12 module loads killed, now 0) didn't change how those pages look: what's broken
on modern news sites is the **CSS layout**, not the scripts. Several sites (Wikipedia,
NPR, NYT, Reddit, Stack Overflow) refuse the TouchPad at their bot walls whether or not
es-lower is on. That is the network fingerprint (TLS ClientHello, HTTP/1.1 only,
header set), not the user agent: curl with either user agent gets the same answers,
and Firefox on the same network gets through. So es-lower is what lets modern
**JavaScript** run (web apps, libraries, widgets), but it doesn't by itself make
today's big sites render.

## What polyfill.js adds

core-js (modules in `core-js-modules.json`, target Chrome 9): Symbol, Promise,
Map/Set/WeakMap/WeakSet with the ES2025 Set methods, the Object/Array/String/Number/Math
statics, Reflect, URL/URLSearchParams, typed arrays + ArrayBuffer/DataView (this WebKit
has none), RegExp flags/dotAll/sticky. Plus whatwg-fetch, the
`@webcomponents/custom-elements` polyfill, and:

- `dom.js`: Event/CustomEvent constructors, matches/closest, ChildNode/ParentNode
  methods, classList, dataset, MutationObserver (over DOM mutation events plus wrapped
  set/removeAttribute), requestAnimationFrame, performance.now/timing/getEntriesByType,
  `document.currentScript`, `Window`, crypto.randomUUID (only when a real
  `getRandomValues` exists), and constructor stubs for SVG/MathML/ShadowRoot so
  `instanceof` checks are false instead of throwing.
- `fixes.js`: V8 2.5 bugs that break correct code (next section).

Each part runs in its own try/catch, and the whole file runs once per global even if it
is loaded twice.

## V8 2.5 runtime bugs found (worked around in fixes.js)

- **GetOwnProperty does `== false` on an internal descriptor array**, so it throws
  "Cannot convert object to primitive value" when a property value has no `toString`
  (`Object.create(null)`). That breaks defineProperty/freeze/seal/
  getOwnPropertyDescriptor (highlight.js, Bootstrap, Chart.js). Fix: a safe
  `Array.prototype.toString`.
- **Function `name`/`length` are read-only.** ES2015 made them configurable, and
  bundlers rename functions with `Object.defineProperty(fn, "name", …)` (Turbopack's
  chunk loader, esbuild `keepNames`). On V8 2.5 that throws, with a garbled message
  ("Cannot redefine property: defineProperty"), and kills the module. Fix: that one
  case is a no-op.
- **core-js RegExp accepts `u` and `s` and ignores them.** Probes test behaviour, and a
  RegExp wrapper translates `\u{…}`, astral characters and astral classes into
  surrogate pairs, and `.` under `s` into `[\s\S]` (marked).
- **core-js Symbols are objects** here, so Babel/SWC's `_toPrimitive` helper threw on
  them (axios). Fix: `Symbol.prototype[Symbol.toPrimitive]`.

## Why it hooks where it does

libWebKitLuna imports exactly two V8 compile entry points, both
`v8::Script::Compile`; the 3-argument overload calls the 4-argument one through the
PLT. So one interposed symbol sees every external script, inline script and `on*=`
handler, with no binary patching. `eval`/`new Function` are not seen (they don't go
through the API), which is what feature detection wants. `type="module"` scripts never
reach the compiler at all: old WebKit skips them, so a site's `nomodule` fallback runs.

A page with no classic script (GitHub: every script is a module) would never compile
anything, so the shim also hooks `FrameLoader::dispatchDidClearWindowObjectInWorld`
(local symbol, patched at load like the CSS parser) and compiles an empty script in
each main-frame document's main world. That loads polyfill.js before any page script,
on every page, and dom.js's layout passes with it.

`LD_PRELOAD` is set only in `/etc/event.d/browserserver`, so WebAppMgr and the webOS
apps, which share `libv8.so`, never load the shim.

BrowserServer drops to uid 1000; the upstart job creates `/var/cache/eslower` for it.
The cache is capped at 24 MB (oldest out). `/var/cache/eslower/off` passes everything
through untouched (A/B testing, and a kill switch). The log is
`/var/cache/eslower/eslower.log`: one line per lowering, cache hit and failure, plus
every uncaught page exception (V8 message listener), which is how a failing site
explains itself.

## V8 2.5 parser quirks found (and worked around in eslower)

- `if (a) do x; while (b); else y` is valid ES5, but V8 2.5 says "Unexpected token
  else". eslower braces every if-branch that has an else.
- BigInt literals (`1n`) have no ES5 form; they fail the whole file. eslower writes
  `BigInt("1")`, so the file parses and only BigInt code fails, when it runs.

## CSS

WebKit 534 drops a whole rule or declaration it can't parse, so one modern construct
costs every style around it. `libWebKitLuna.so` ships with its symbol table, so the
entry is easy to find: every stylesheet reaches
`WebCore::CSSParser::parseSheet(CSSStyleSheet*, const String&, int, RuleRangeMap*)`
(not exported, so `LD_PRELOAD` alone can't interpose it). At load the shim checks
the first instructions are the expected ones, points them at its own function
(`ldr pc,[pc,#-4]` plus the address), and keeps a trampoline with the two displaced
instructions to call the original. The hook converts the UTF-16 sheet text to UTF-8,
runs `csslower` (cached by SHA-256 of input and helper), and hands the parser a new
`WTF::String` from WebKit's own `String::fromUTF8`.

`csslower` passes, in order:

| Pass | What | Why |
|---|---|---|
| `var()` | resolved from the sheet's global custom properties (`:root`, `html`, `body`, and "theme" selectors: class-only or attribute-only, defining 50+ of them or listed with `:root`, not dark/high-contrast/colourblind variants), plus those earlier sheets from the same origin defined (the shim keeps them per origin, saved in `cache/vars-<origin hash>.css` so a second visit has them whatever the load order, and passes them in) | WebKit 534 has no custom properties; sites like The Verge use thousands. GitHub's themes are `[data-color-mode=light][data-light-theme=light]` |
| theme islands | the plain dark theme's values travel as `--esldark-<name>`; a rule whose `var()`s come out differently in it gets a copy for `ISLAND X, X ISLAND` | Primer switches theme per element: GitHub's logged-out header is a dark island in a light page and showed dark text on dark |
| scoped custom properties | a name defined only on ordinary rules (never globally), like Primer's `.PageLayoutRoot{--pane-width-large:…}`: a rule using it gets copies for elements inside each definer (`S X`), for the definer itself (`X` + S's classes), merged into a compound that shares S's class or id, or the rule itself when it already includes S; @media variants of the definer get copies in that @media. Skipped: names with 9+ definers, bare `0` placeholders (filled in at run time), copies over a byte budget (an eighth of the sheet, at least 20 KB). `ESL_NOSCOPED=1` turns the pass off | previously such declarations were dropped |
| runtime custom properties | declarations whose `var()` has no static value, every non-global definition and the globals they reach go into a JSON table after the CSS (`/*@@eslrt@@*/`; media queries lowered to px `min`/`max`). The shim cuts it off, queues it, and pushes it into `window.__eslRTq` just before the next script the page compiles; dom.js then resolves values set at run time (`style="--x:…"`, `style.setProperty('--x',…)`) per element and writes rules `SELECTOR[data-eslrt="N"]{…}` into one `<style>` (see POLYFILLS.md). `ESL_NORT=1` turns the table off | page JS can't read the sheets: all 21 of GitHub's CDN sheets give `cssRules` null cross-origin. GitHub's tables: 60–150 KB per sheet |
| media queries | `rem`/`em` → px (×16); px-only `calc()` folded (`calc(768px - .02px)` → `767.98px`) | 534 evaluates neither; GitHub's `(width>=63.25rem)` never matched, so mobile-only header parts showed |
| Lightning CSS, target Safari 5 | nesting, media-query ranges, colour syntax, `-webkit-` prefixes including the 2009 `-webkit-box` flexbox | |
| logical properties | `margin-inline-start` → `margin-left` etc., left-to-right | Lightning CSS's own fallback emits 19 `:lang()` selectors per rule |
| math | `calc()`/`min()`/`max()`/`clamp()` and `vw`/`vh` folded to px at 1024×768, 1rem = 16px; `width:min(P%,X)` → `width:P%;max-width:X` | none of these exist in WebKit 534 |
| `aspect-ratio` | `height:0;padding-bottom:N%` (or a px height when the width is px); never on img/video/iframe | image cards collapse to zero height without it |
| `:is()`/`:where()` | expanded to selector lists; `:not(a,b)` → `:not(a):not(b)` | Lightning CSS's nesting output is full of `:is()` |
| flex-wrap | `-webkit-box` taken back out of wrapping containers (but the element's own `-webkit-box-flex`/ordinal group as an item stay: GitHub's tab list lost its flex-grow and hid "Insights"; `-webkit-box-orient` stays too, inert on a block, so dom.js can tell a column from a row); every rule asking for wrap also gets `-webkit-box-lines:multiple` as a marker, which `dom.js` turns into floats at run time | the 2009 model can't wrap: a wrapping row became one endless line. Utility CSS (Primer, Bootstrap, Tailwind) puts `display:flex` and `flex-wrap:wrap` in separate rules, so only the cascade knows which elements wrap (GitHub's Pinned tiles and header: page 2168 px wide → 1024) |
| flex-basis | the basis of a `flex`/`flex-basis` declaration is copied into `-webkit-marquee-increment` (inert outside marquees; its default, `medium`, stands for auto; `0` becomes `0px`) | the 2009 model has no basis and getComputedStyle doesn't report one; dom.js reads the marker to size a wrapping row's growing items (GitHub's README column, `flex:1 1 0`, beside the 320 px About pane) |
| inset box-shadow | inset layers dropped from `box-shadow`/`-webkit-box-shadow` (`none` if nothing is left) | WebKit 534 paints an opaque copy of a rounded box with an inset shadow about twice its width to the right: GitHub's file search box left a black bar over the About heading (the radius can come from another rule, so it goes everywhere) |
| small fixes | `overflow:clip` → `hidden`; hiding `clip-path` (sr-only `inset(50%)`, `rect(0 0 0 0)`) also gets `clip:rect(0,0,0,0)`; `:focus-visible` → `:focus`, `:not(:focus-visible)` and `:not(:focus-within)` dropped; a `::before{content:attr(…);display:block;height:0;visibility:hidden}` width-reserving trick makes its host inline-block; `display:contents` gets a marker for dom.js | apple.com was 4067 px wide from one `overflow:clip`; GitHub showed "Fork 3 (3)" and double-width tab labels |
| dedupe | identical adjacent rules dropped | Lightning CSS writes `:-webkit-any()` and `:is()` twins that expand to the same thing |

`tools/sites.sh <nduid> cssoff …` A/Bs stylesheets alone. Custom properties travel
between a site's sheets as a sorted list of only the ones each sheet uses, so a
sheet's input, and its cache entry, is the same on every visit. The helper runs with
a 5 s limit for a stylesheet and 30 s for a script; past that the original is used
and the source is remembered as failed.

## Hard limits (no polyfill can fix these)

- **Proxy.** Vue 3, Alpine 3, MobX 6 and other Proxy-based reactivity can't run.
  ES5 has no way to trap property access on arbitrary keys.
- **No SVG, MathML or WebGL in this WebKit build.** `SVGElement` etc. are stubbed so
  `instanceof` tests don't throw. Inline `<svg>` icons are redrawn on a canvas by
  dom.js; SVG images (`<img src=x.svg>`, CSS backgrounds, masks) still don't draw.
- **Custom properties read back from computed style.** `getComputedStyle(el)
  .getPropertyValue('--x')` returns `''`: wrapping getComputedStyle slowed every layout
  read. Inline values (`el.style.getPropertyValue('--x')`) are answered.
- **CSS Grid** has no WebKit 534 equivalent; grid layouts fall back to block flow.
- **Regex features** (`u`/`y`/`s` flags, lookbehind, named groups) are only partly
  lowered by SWC.
- **Speed.** First visit lowers at ~4.5 s per MB of script, blocking the page; cached
  visits are fast. Lowered generator/regex-heavy code also runs slower: marked takes
  ~5.7 s and highlight.js ~3 s even from cache.
- **Intl** (luxon, `toLocaleString` options): not polyfilled, too large.
- **`window.crypto`** doesn't exist. It isn't faked: a `getRandomValues` backed by
  `Math.random` would be a security lie.

## Open questions before this could ship

- **Every script compiles twice** (log shows "lowered" then a "cache" hit for the
  same source); worth understanding before measuring speed further.
- **The CSS hook patches libWebKitLuna code at load** (two instructions at
  `CSSParser::parseSheet`). It checks the bytes first and leaves any other build
  alone, but a shipping version should be a static patch in the CE libWebKitLuna,
  like the emoji font slot, rather than a runtime write to a code page.
