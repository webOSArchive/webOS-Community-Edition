# CSS lowering experiment (2026-12-12)

Question: before reverse-engineering a CSS hook into libWebKitLuna, how much
would lowering modern CSS for WebKit 534.6 actually help real sites?

Method: fetch a page and all its stylesheets (`fetch.js`), lower the CSS ahead
of time (`lower.js`), and build two local copies of the page that differ only in
CSS (`build.js`): `page-orig.html` and `page-low.html`. Screenshot both on a
TouchPad. `audit.js` counts the modern features each site uses. Site data is
not committed; run `npm i` then `node fetch.js <name> <url>` and
`node build.js <name>`, copy `<name>/` to `/media/internal/cssexp/` on a device.

Lowering (`lower.js`):
- `var()` resolved against custom properties declared on `:root`/`html`/`body`,
  or on any selector matching the page's actual `<html>`/`<body>` element
  (vanilla-extract theme classes); unresolvable declarations dropped.
- postcss-preset-env (stage 0, Safari 5): `:is()`/`:where()`, media-query
  ranges, logical properties, modern colours, nesting.
- postcss-calc; `@container`/`@property` dropped, `@layer` unwrapped.
- autoprefixer for Safari 5: modern flexbox to the 2009 `-webkit-box` model.

## Results

| Site | Modern CSS used | Lowered page | What did it |
|---|---|---|---|
| BBC News | grid 212, flex 123, no vars | horizontal nav bar and sub-nav instead of a 15-line vertical list; headlines laid out | flexbox → `-webkit-box` |
| MDN | 764 `var()`, 160 `:is()`/`:where()`, 30 range queries | the article itself instead of a page-long nav list | selector + media-query lowering; flexbox tidies the header |
| The Verge | 5,818 `var()`, 1,336 flex, 96 grid | real layout, but squeezed into a ~300 px column with image garbage | **flexbox translation hurts here**: without it the page is readable at full size |

Conclusions:
- CSS lowering pays off on real sites, more visibly than JavaScript lowering did.
- The block-level wins are cheap and safe: `:is()`/`:where()`, range media
  queries, `@layer`, `var()`. WebKit 534 drops a whole rule or block it can't
  parse, so one modern selector costs a whole rule.
- Flexbox → `-webkit-box` is a scalpel, not a hammer: right for simple rows
  (nav bars), wrong for wrapping or shrinking layouts (card grids). A real
  implementation should translate only containers it can map faithfully
  (no `flex-wrap`, no `flex-shrink` reliance) and leave the rest as block flow.
- Grid stays unfixable; pages fall back to block flow.
- Not explored: `min()`/`max()`/`clamp()` (dropped by WebKit 534 and probably
  behind The Verge's narrow column), and the image glitches.
