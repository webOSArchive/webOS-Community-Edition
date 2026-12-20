# es-lower polyfills

What `polyfill/polyfill.js` adds to the TouchPad browser (WebKit 534.6, V8 2.5.9).
It runs once per page, before the page's own scripts. Each feature is added only
when the browser lacks it.

## JavaScript built-ins (core-js, target Chrome 9)

| Area | Added |
|---|---|
| Symbol | `Symbol`, `description`, `iterator`, `asyncIterator`, `toStringTag`, `toPrimitive` |
| Promise | `Promise`, `finally`, `allSettled`, `any`, `withResolvers` |
| Collections | `Map`, `Set`, `WeakMap`, `WeakSet`; Set `union`, `intersection`, `difference`, `symmetricDifference`, `isSubsetOf`, `isSupersetOf`, `isDisjointFrom`; `Map.groupBy` |
| Object | `assign`, `entries`, `values`, `fromEntries`, `getOwnPropertyDescriptors`, `setPrototypeOf`, `is`, `hasOwn`, `groupBy`; ES2015 versions of `keys`, `freeze`, `seal`, `getPrototypeOf` and the rest |
| Array | `from`, `of`, `includes`, `find`, `findIndex`, `findLast`, `findLastIndex`, `fill`, `flat`, `flatMap`, `at`, `copyWithin`, `toSorted`, `toReversed`, `toSpliced`, `with`, iterators |
| String | `includes`, `startsWith`, `endsWith`, `repeat`, `padStart`, `padEnd`, `trimStart`, `trimEnd`, `at`, `replaceAll`, `matchAll`, `codePointAt`, `fromCodePoint`, `raw`, `isWellFormed`, `toWellFormed`, iterator |
| Number / Math | `Number.isNaN`, `isFinite`, `isInteger`, `isSafeInteger`, `EPSILON`, `MAX/MIN_SAFE_INTEGER`, `parseFloat`, `parseInt`; `Math.trunc`, `sign`, `log10`, `log2`, `hypot`, `cbrt`, `clz32`, `imul`, `fround`, `expm1`, `log1p` |
| Reflect | `construct`, `apply`, `ownKeys`, `getPrototypeOf`, `has`, `defineProperty`, `get`, `set`, `deleteProperty` |
| Binary data | `ArrayBuffer`, `DataView`, all typed arrays (`Uint8Array` … `Float64Array`) with `from`, `of`, `fill`, `set`, `subarray`, `slice`, `indexOf`, `includes`, iterators. This WebKit has none |
| RegExp | `flags`, `sticky` (`y`), and ES2015 `match`/`replace`/`search`/`split` behaviour |
| Misc | `globalThis`, `queueMicrotask`, `JSON.stringify` fixes, `Date` `toPrimitive` |

## Web APIs

| Added | Source | Notes |
|---|---|---|
| `fetch`, `Headers`, `Request`, `Response` | whatwg-fetch | over `XMLHttpRequest` |
| `URL`, `URLSearchParams` | core-js | |
| `NodeList`/`HTMLCollection` `forEach` and iterators | core-js | |
| `customElements` | @webcomponents/custom-elements | `class X extends HTMLElement` works once lowered |
| `MutationObserver` | dom.js | over DOM mutation events, plus wrapped `setAttribute`/`removeAttribute`. Attributes set by the HTML parser are not seen |
| `classList` | dom.js | `add`, `remove`, `toggle`, `contains`, `replace` |
| `dataset` | dom.js | |
| `Event` and `CustomEvent` constructors | dom.js | |
| `matches`, `closest`, `toggleAttribute` | dom.js | |
| `remove`, `before`, `after`, `replaceWith`, `append`, `prepend`, `replaceChildren` | dom.js | |
| `requestAnimationFrame` | dom.js | timer-based |
| flex-wrap layout | dom.js | a horizontal `-webkit-box` whose cascade ends with csslower's `-webkit-box-lines:multiple` marker becomes a block with floated children, broken into lines the way flex-wrap does (each line's first child gets `clear:left`, so short tiles don't snag under tall ones; no grow, shrink or justify). Scans at DOMContentLoaded and load, on DOM inserts for 15 s after load, and again after a resize |
| flex-wrap rows that fit | dom.js | a wrapping row (2-8 in-flow children, at least 100 px wide) with a growing child that has a basis (csslower's `-webkit-marquee-increment` marker) is laid out on one line when the children fit: every child floats, the rigid ones measured at their own width, the growing ones given basis + their share of the room left. When they don't fit, it wraps as before. Re-measured every scan, so a width that arrives later (a run-time custom property) is picked up. GitHub's README column and About pane |
| flex-shrink | dom.js | same scans: a horizontal `-webkit-box` (overflow visible) whose children run past its right edge gets its widest rigid child flexed (`-webkit-box-flex:0.0001`), so the 2009 box shrinks it as a modern row would; up to 3 rounds (GitHub's header: width:100% search slot pushed Sign up off the page) |
| absolutely positioned flex children | dom.js | a child of a `-webkit-box` with left/right (or top/bottom) both auto gets `left`/`top` set to where justify-content and align-items would put it (Apple's hero images sat after the in-flow items and were clipped). All reads first, then all writes |
| negative margins in flex items | dom.js | a block flex item whose first/last child has a negative vertical margin becomes a vertical `-webkit-box`, which keeps the margin inside as a flex item does (GitHub's nav: `margin-block:-20px` + `padding-block:20px` made the row 68 px instead of 28) |
| `display:contents` | dom.js | csslower marks such rules with `-webkit-marquee-style:alternate` (other display rules in the sheet reset it). Inside a horizontal box the element becomes a growing horizontal box, so its children line up as the parent's items would (Apple's desktop menu); elsewhere it stays a block |
| inline SVG | dom.js | this WebKit draws no SVG and parses `<svg>` into the HTML namespace. If a 10×10 test SVG doesn't lay out, each visible `<svg>` is drawn on a `<canvas>` put before it (the svg stays, hidden): paths (all commands, arcs as Béziers), circle, ellipse, rect, line, polyline, polygon, `<g>`, transforms, fill/stroke/opacity from attributes or computed CSS, `currentColor`, viewBox. Margins, float and position set on the svg by tag selectors are copied over. Two phases (all reads, then all draws). No gradients, masks, clip paths, `<use>` or text |
| `matchMedia` | dom.js | `styleMedia.matchMedium` or a probe rule; `addListener`/`addEventListener`, fired on resize |
| `AbortController`, `AbortSignal` | dom.js | `abort`, `timeout`, `any`, `throwIfAborted` |
| `performance.now`, `timing`, `getEntriesByType`, `mark`/`measure` stubs | dom.js | timing values are approximate |
| `document.currentScript` | dom.js | the last script element |
| `crypto.randomUUID` | dom.js | only if a real `crypto.getRandomValues` exists (it doesn't on this WebKit, so nothing is added) |
| `Window` | dom.js | constructor name for `instanceof Window` |
| `SVGElement`, `SVGSVGElement`, `MathMLElement`, `ShadowRoot` | dom.js | stubs only, so `instanceof` checks return false instead of throwing. Nothing renders |

## CSS custom properties at run time (dom.js)

csslower resolves `var()` ahead of time; values a page sets on elements it can't see.
It sends a table instead (through the shim, see README): `r` = declarations using a
name with no static value, `d` = non-global definitions, `g` = the globals they reach.
dom.js:

- finds elements setting custom properties: `[style*="--"]` plus inline declarations
  written with `style.setProperty('--x', …)` (kept in `style.__eslv`; WebKit 534 drops
  unknown properties, so the wrapper stores them and `getPropertyValue`/`removeProperty`
  answer from there);
- takes the names they set and every definition that depends on them (reverse index);
- for each `r` entry using one: queries its selector (pseudo-elements and `:hover`
  etc. stripped for the query), resolves the value at each element (nearest ancestor
  with an inline value or a matching `d` selector and media; self-reference invalid;
  fallbacks honoured), and writes `SELECTOR[data-eslrt="N"]{prop:value}` with the
  original pseudo parts, `!important` and `@media`, into one `<style data-esl=vars>`;
  that sheet goes through csslower like any other, so calc() etc. are lowered;
- reruns on DOMContentLoaded, load, `setProperty`, and page growth (8 s apart once
  loaded; skipped when nothing changed); stops at 800 ms of work per run, 400 elements
  per selector, 3000 rules.

## V8 2.5 bug fixes (fixes.js)

| Bug | Fix | Broke |
|---|---|---|
| `defineProperty`/`freeze`/`getOwnPropertyDescriptor` throw "Cannot convert object to primitive value" on values without `toString` | safe `Array.prototype.toString` | highlight.js, Bootstrap, Chart.js |
| Function `name`/`length` can't be redefined | `Object.defineProperty(fn, "name", …)` becomes a no-op | BBC, The Verge (Turbopack, esbuild `keepNames`) |
| `u` and `s` regex flags accepted but ignored | RegExp wrapper translates `\u{…}`, astral characters and `.` under `s` | marked |
| polyfilled Symbols are objects, so `toPrimitive` helpers throw | `Symbol.prototype[Symbol.toPrimitive]` | axios |

## Deliberately not added

| Missing | Why |
|---|---|
| `Proxy` | can't be emulated in ES5 (Vue 3, Alpine 3 reactivity) |
| `Intl` | far too large |
| `crypto.getRandomValues` | faking it with `Math.random` would be a security lie |
| `BigInt` | literals are rewritten to `BigInt("…")` calls so files parse; `BigInt` itself does not exist |
| SVG, WebGL, CSS features | not reachable from JavaScript |
