# webOS CE 3.4.0: plan

Status: draft, 2026-12-19. Nothing here is built yet. 3.3.0 is released (Wi-Fi 600207,
AT&T 600208, both by OTA from 3.2.0).

Three workstreams:

1. **Library refresh**: newer releases of the libraries the browser engine uses to read
   web and mail content, swapped in place.
2. **Enterprise Wi-Fi**: a modern wpa_supplicant so WPA2-Enterprise networks (eduroam
   and others) that refuse TLS 1.0 work again. Users have reported this.
3. **Browser, second pass**: what es-lower left open in 3.3.0, plus new polyfills.

Delivery is the usual route: bake, then rootfs-diff OTA payloads from 600207 and
600208 ([OTA-PLAN-3.3.0.md](OTA-PLAN-3.3.0.md) is the template). Marks: 3.4.0 builds
are 6003xx. `/` must stay under 90% ([KNOWN-ISSUES](../KNOWN-ISSUES.md), 3.2.0 limits);
the 4G image has the least room.

---

## 1. Library refresh (Tier 1)

### Why

`/usr/lib/libWebKitLuna.so` (the browser engine for the browser and every Mojo and
Enyo app) links zlib, libpng, libjpeg, giflib, libxml2, sqlite3 and freetype. All seven
date from 2008 to 2011 and parse content from the web and from mail. Each has a later
release with the **same SONAME and a compatible ABI**, so the file is replaced in place
and nothing that links it is rebuilt.

### What

| Library | Ships (3.1.0 rootfs) | Target | Linked by | Notes |
|---|---|---|---|---|
| zlib | 1.2.3 | 1.3.1 | 28 binaries, boot path included | Highest blast radius: boot rehearsal required |
| libpng | 1.2.44 (`libpng12.so.0`) | 1.2.59 | 8 | Last of the 1.2 line. `libpng.so.3` has no users: leave it |
| libjpeg | 6b (`libjpeg.so.62`) | libjpeg-turbo, jpeg62 ABI | 9 | NEON decoding: Photos and the browser get faster |
| giflib | 4.1.6 (`libgif.so.4`) | 4.2.3 | libWebKitLuna only | Same API; 5.x is not ABI-compatible |
| libxml2 | 2.7.2 | 2.9.14 | 17 (PmWiFiService too) | Pin 2.9.x: 2.12+ changes public structs and API |
| sqlite3 | 3.6.20 | current 3.4x | 7 | Web storage; check `sqlite3-palm-extension` still loads |
| freetype | 2.3.12 | 2.13.x | 12 | Text could render differently: check by eye. Build without harfbuzz/brotli |
| c-ares | 1.7.4 | current 1.x | system curl, libpalmsocket, both ssl11 curls | DNS replies are network input; `.so.2` ABI kept |

Left out on purpose:

- **expat** (1.95.8, `libexpat.so.0`): 2.x has a different SONAME, and its users are
  fontconfig, `fc-cache` and **trenchcoat** (NVRAM and boot). No untrusted input.
  Not worth the risk.
- glibc, udev, upstart, BusyBox, Node, Qt, GStreamer, PulseAudio, ICU: foundations or
  Palm-patched; see the reasoning in the 2026-12-19 session. Fix specific bugs instead.

### How

- **Toolchain**: the Palm PDK `arm-none-linux-gnueabi-` gcc 4.3.3, the same one
  OpenSSL-legacyWebOS uses (`build-openssl.sh`: `-march=armv7-a -mtune=cortex-a8
  -mfpu=neon`, no `-mfloat-abi`, so the ELF float-ABI flags match the device). Links
  against the device's glibc 2.8. Check that each release still builds with gcc 4.3.3:
  libjpeg-turbo (CMake, NEON assembly path) and sqlite are the likeliest to need care.
- **ABI check before any device**: for each library, compare exported symbols old vs new
  (`nm -D --defined-only`); every symbol the old one exported must still exist, with
  the same symbol version where versioned. Then list every undefined symbol the image's
  consumers import from it (the `needs` scan from 2026-12-19) and confirm each resolves.
- **Packaging**: one CE package, `packages/libs-refresh/` (name open), that installs the
  new files over the stock ones and keeps the stock copies for removal, like the
  UberKernel audio package. Baked into the image; carried by the OTA as an ipk.
  Replacing an in-use library: write the new file and rename over the old (never
  truncate in place); running processes keep the old inode until restart.
- **Size**: about neutral. libjpeg-turbo is larger than 6b; measure before the bake.

### Testing

- Non-persistent first: copy one library at a time to a test path on device C and run
  BrowserServer with `LD_LIBRARY_PATH`, before anything replaces a file on `/`.
- zlib: full boot rehearsal on device C (it loads during boot), then a Luna restart,
  then an OTA rehearsal.
- `ce-test-full` (185 tests) on the bake, then on the OTA'd device.
- By hand: the 16-site browser A/B from ES-LOWER-OTA-PLAN.md, Photos (open, zoom,
  rotate and crop a large JPEG; compare decode time), an email with PNG/GIF/JPEG
  attachments, text in the launcher, Settings and the browser (freetype), a WebKit
  site using local storage (sqlite).

---

## 2. Enterprise Wi-Fi (Tier 2)

### The problem

Users report WPA2-Enterprise networks failing (eduroam named). The device's
wpa_supplicant is 0.6.10, linked to OpenSSL 0.9.8k, which speaks **TLS 1.0 only**.
Current RADIUS servers commonly require TLS 1.2 (FreeRADIUS 3.2 defaults to it), so
PEAP, TTLS and EAP-TLS fail during the TLS tunnel no matter what the user enters.

### What we found (3.1.0 rootfs, 2026-12-19)

- **PmWiFiService** (closed, Palm) owns Wi-Fi. It starts `wpa_supplicant` itself, writes
  `/tmp/.wpa_supplicant.conf` (`ctrl_interface=/var/run/wpa_supplicant/`), and talks to it
  **only through the standard control socket** (`/var/run/wpa_supplicant/eth0`):
  `ATTACH`, `ADD_NETWORK`, `SET_NETWORK`, `ENABLE_NETWORK all`, `STATUS`,
  `DISCONNECT`, `REASSOCIATE`, `RECONFIGURE`, and the `CTRL-EVENT-*` messages.
- The network fields it sets are all standard: `ssid`, `key_mgmt` (`NONE`, `WPA-PSK`,
  `WPA-EAP IEEE8021X`), `psk`, WEP keys, `eap` (PEAP, TTLS, TLS, FAST, LEAP), `identity`,
  `anonymous_identity`, `password`, `phase1`, `phase2`, `client_cert`, `private_key`,
  `private_key_passwd`, `pac_file`, `proactive_key_caching`, `priority`, and
  **`ca_path "/var/ssl/trustedcerts"`**.
- The driver is the out-of-tree `ar6000` module on `eth0`; the supplicant runs over
  **wireless extensions** (`wext`). PmWiFiService drives scanning through the driver
  itself.
- Palm's wpa_supplicant also registers a Luna service, `com.palm.wifi.supplicant`, whose
  only methods set debug and message levels. Nothing in the image calls it.

So upstream wpa_supplicant (BSD-licensed, current 2.11) built with `CONFIG_DRIVER_WEXT`
against CE's OpenSSL 1.1.1 should drop in behind PmWiFiService without touching it.

### Plan

1. **Capture the as-is on a test device (read-only; ask first):** the exact
   `wpa_supplicant` command line (`ps`), the generated `/tmp/.wpa_supplicant.conf`,
   and a control-socket transcript (`wpa_cli -p /var/run/wpa_supplicant` with `-d`
   logging) for an open, a WPA2-PSK and an enterprise join. This fixes what the new
   binary must accept and print.
2. **Build** wpa_supplicant 2.11 with the PDK toolchain against `/usr/lib/ssl11`
   (RPATH, as the TLS packages do), `CONFIG_DRIVER_WEXT=y`, EAP PEAP, TTLS, TLS, FAST,
   LEAP, MSCHAPv2, GTC, MD5; no D-Bus, no P2P, no nl80211. TLS 1.3 for EAP stays off
   (the 2.11 default).
3. **Certificates:** `ca_path /var/ssl/trustedcerts` holds 0.9.8-style hash links. The
   CE OpenSSL build already finds those (f6ebc14, see KNOWN-ISSUES / mail), so build
   against that libssl and test with a Certificate Manager-installed private CA.
4. **Compatibility diff:** replay the step 1 transcript against the new binary on the
   bench. Watch the `STATUS` fields PmWiFiService parses (`wpa_state`, `ssid`,
   `key_mgmt`, `pairwise_cipher`) and the event strings; 2.x adds lines, which must not
   confuse its parser. If something differs, a small compatibility patch in our build.
5. **Install:** keep Palm's binary as `wpa_supplicant.palm`; the new one goes at
   `/usr/sbin/wpa_supplicant`. A one-file switch (like the Modern Polyfills preference)
   puts the old one back without a reflash, for anyone the new one fails.
6. **Test matrix** (on hardware):
   - open, WPA2-PSK (TKIP and CCMP), WPA/WPA2 mixed, a WPA2/WPA3 transition-mode router;
   - enterprise: PEAP-MSCHAPv2 and TTLS-PAP against a local FreeRADIUS 3.2 in Docker
     with `tls_min_version = "1.2"` (fails on 3.3.0, must pass on 3.4.0), plus EAP-TLS
     with a client certificate; and a real eduroam network if a tester has one;
   - sleep and wake, roaming between two APs, router reboot, airplane mode toggle,
     Luna restart, and the USB-connected state;
   - the hotspot sign-in (captive portal) path, which also goes through PmWiFiService.

Not expected: WPA3-only (SAE) networks. That likely needs driver and firmware support the
ar6000 stack doesn't have. Find out during step 1, but don't promise it.

Open questions for the user:
- Is a tester with real eduroam (or another enterprise network) available?
- The Wi-Fi fix is independent of the rest. Should it ship early as a hotpatch OTA if
  it is ready first?

---

## 3. Browser, second pass

Starting point: es-lower shipped in 3.3.0 ([ES-LOWER-OTA-PLAN.md](ES-LOWER-OTA-PLAN.md),
[packages/es-lower/README.md](../packages/es-lower/README.md),
[POLYFILLS.md](../packages/es-lower/POLYFILLS.md)). The user's two focus items
(2026-12-19) are **viewport handling** and **more modern syntax**. Everything else is
a later list.

### 3.1 Viewport: obey the page's hints

**What happens today (read from source, 2026-12-19).**
The path is WebKit → BrowserServer → BrowserAdapter → the app:

1. WebKit parses `<meta name="viewport">` and calls `BrowserPage::viewportTagParsed`
   in BrowserServer ([../BrowserServer](../../BrowserServer) `Src/BrowserPage.cpp`).
   It clamps the values, sets the **layout width** (never narrower than the window),
   and sends `MetaViewportSet` to the adapter. This part works.
2. BrowserAdapter (`/usr/lib/BrowserPlugins/BrowserAdapter.so`, source in
   [../BrowserAdapter](../../BrowserAdapter), isis-project, Apache 2.0; its strings and
   API match the shipped plugin) stores the scales but **never uses `initialScale`**.
   In `msgContentsSizeChanged` it fits the page: zoom = window width / **contents**
   width. `minZoom` is also always raised to that fit zoom.
3. The Enyo web view's `metaViewportSet` handler is an empty function
   (`enyo/0.10/.../BasicWebView.js`), so the browser app never steps in.

So a page that says `width=device-width, initial-scale=1` but has one element wider
than the window (common: a lowered flex row that no longer shrinks, a wide image, an
off-screen menu) is zoomed out until the whole overflow fits. That matches the
apple.com, homedepot.com and GitHub symptoms. Desktop pages without a viewport tag are
correct to fit-to-width and must keep doing so.

**Trace, 2026-12-19** (device d3a223af, 600207; strace on BrowserServer's writes to
the adapter, decoded as YAP messages; no device changes):

| Site | Viewport tag | `MetaViewportSet` (initial, min, max, w, h) | Contents width | Result |
|---|---|---|---|---|
| github.com/webOSArchive | `width=device-width` | 0.25, 0.25, 2.0, 1024, 2744 | 1024, then **2168** | zoomed out to 0.47 |
| apple.com | `initial-scale=1` | **1.0**, 0.25, 2.0, 1024, 686 | 1024, then **4067** | zoomed out to 0.25 |
| news.ycombinator.com | yes | not captured (BrowserServer restarted) | | looks right |
| info.cern.ch | none | | | looks right |

`MetaViewportSet` always came before the first contents size, and no `(0,0)` size was
sent, so the "hints thrown away on a new page" suspect is ruled out for these sites.
0.25 is BrowserServer's "no initial scale given".

**GitHub is a CSS bug, not a viewport bug.** A copy of the page served from the
workstation, with a script that reported every element extending past 1024 px,
showed that the Pinned list `ol.d-flex.flex-wrap` is a horizontal `-webkit-box`, so its
six 360 px tiles sit in one row (6 × 360 = 2160 ≈ 2168). csslower's flex-wrap pass
only fires when `flex-wrap: wrap` is in the **same rule** as `display: flex`.
Primer (like Bootstrap and Tailwind) puts them in separate utility classes (`.d-flex`,
`.flex-wrap`), so the pass never sees the pair. The header also overflows a little
(sign-in buttons at x ≈ 1470–1560): a horizontal box whose items don't shrink.
A current mobile browser would also shrink GitHub to fit if it overflowed (no
`initial-scale`), so the fix is to stop the overflow.

**Fix A (csslower): flex-wrap across rules.** When a rule sets `flex-wrap: wrap` on
its own, emit for that selector what makes the 2009 model behave: the container
leaves `-webkit-box` (`display: block`, keeping `!important` if the source had it),
its direct children float left, and a clearfix contains them. Two 360 px tiles then
sit per 720 px row, as intended. Same for `flex-flow: … wrap`. Check that a child
which is itself `d-flex` keeps its own box layout while floated.

**Fix B (viewport): honour a declared initial scale.** Apple declares
`initial-scale=1` and still opens at 0.25 because the adapter fits the 4067 px
overflow. Current browsers open such a page at the declared scale and let the user
zoom out to see the overflow. New rule: with a declared initial scale, the first zoom
is that scale (× window width / layout width); without one, fit to contents as now.
Zooming out to fit stays possible either way. Apple's 4067 px is probably also its own
CSS overflow (`overflow: clip` and similar, which WebKit 534 drops, are suspects) and
needs the same measuring pass.

**Where to put fix B, in order of preference:**
1. **In BrowserServer, through the es-lower shim** (already loaded there, under the
   Modern Polyfills switch). The stock BrowserServer exports
   `BrowserPage::viewportTagParsed` and `BrowserServerBase::msgContentsSizeChanged`
   with symbols. Calls inside the executable don't go through the PLT, so these need
   the load-time patch the shim already uses for CSSParser, not plain interposition.
   When the page declared an initial scale, report the layout width as the first
   contents size, so the adapter's own fit comes out at the page's scale; later sizes
   pass through. Ships with es-lower, needs no new binaries. Whether the user can then
   still zoom out to the full overflow needs checking.
2. **Rebuild BrowserAdapter.so from source** with the rule above. The correct fix
   (sideways scroll keeps working), but a new binary inside every app that uses a web
   view. Needs the isis build deps (AdapterBase, npapi headers, Piranha, pbnjson) and
   a check that its YAP message set matches the 3.0.5 BrowserServer.
3. Binary-patch the stripped stock BrowserAdapter.so: only if 2 won't build.

**Status, 2026-12-19 (later):**
- Fix A is in (4139180): csslower marks every wrapping rule with
  `-webkit-box-lines:multiple`, and dom.js turns a marked horizontal box into a block
  with floated children. On a served copy of the GitHub org page the Pinned tiles wrap
  two per row and the page goes from 2168 to 1558 px (the rest is the header row,
  next).
- **On the live GitHub site it does nothing**, because GitHub has no classic scripts:
  every script is `type="module"` (plus JSON and an import map). WebKit 534 compiles
  none of them, so the shim's `Script::Compile` hook never fires and polyfill.js,
  dom.js included, never runs. The same is true of any page with no classic script.
- **Needed: run the polyfill in every page, scripts or not.** libWebKitLuna has
  `WebCore::FrameLoader::dispatchDidClearWindowObjectInWorld(DOMWrapperWorld*)` and
  `WebCore::ScriptController::executeScript(const String&, bool, ShouldAllowXSS)`
  (local symbols, hookable like the CSS parser and the user-agent hooks). Hook the
  first; for the main world, compile an empty script through the second, which
  enters the page's context and lets the existing hook run polyfill.js. Unknowns: the
  `Frame*`/`ScriptController*` offsets, and whether the call fires before a page has
  a window shell. This is also the entry point the ES-modules loader (3.2) needs.
- **3.3.0 bug found on the way** (346d80b, ships with 3.4.0, user decision): the
  shim's 32-bit millisecond clock went negative on 2026-12-16 18:00 UTC, and while it
  is negative polyfill.js is never loaded. Windows alternate every ~24.9 days (good
  again 2027-01-10 15:00 UTC, bad again from 2027-02-04 11:00 UTC). With the fixed
  shim on d3a223af, the es-lower test page passed every check again (the d3 check
  needs a `d3.min.js` the repo doesn't carry). Device restored to as-shipped after.

**Status, 2026-12-19 (evening): the run-everywhere hook works; GitHub's org page fits.**
- The shim hooks `FrameLoader::dispatchDidClearWindowObjectInWorld` (0x3391e8). After
  the original, for the main world of the main frame (`FrameLoader::isLoadingMainFrame`,
  0x338d34), it runs `";"` through `ScriptController::executeScript` (0x71e3e8) on
  `Frame+0x304`; that compile goes through the Script::Compile hook, which loads
  polyfill.js in the page's context. Iframes are left out: the pass costs 0.85-1.5 s
  on the TouchPad, and ads are script-less iframes. The bake checks the new offsets.
- polyfill.js can now run before `<html>` exists: the custom-elements polyfill threw
  on `document.documentElement`, and now waits for it.
- dom.js gained two passes. Line breaking: floats snagged short tiles under tall ones,
  so each line's first child gets `clear:left`. Flex-shrink: a horizontal box whose
  children overflow it gets its widest rigid child flexed (GitHub's header: the
  width:100% search slot pushed "Sign up" off the page). Flexing every child instead
  squeezed nav links until they overlapped.
- Live https://github.com/webOSArchive/: contents 2168 → **1024**; Pinned is a
  clean 2×3 grid; the header fits. HN, Wikipedia (mobile), NPR unchanged. apple.com is
  staggered, but identical with the pre-flex-wrap polyfill (not caused by this; still the
  measuring-pass item). No crash reports. Left installed on d3a223af for the user.

**Status, 2026-12-19 (late): GitHub repo pages and apple.com.** The user's "not
systemic" was right; each fix below is general, found on these two sites:
- **Fix B, in the shim** (BrowserServer is non-PIE, fixed addresses; prologues are
  checked): `msgLoadStarted` 0x1f640, `msgMetaViewportSet` 0x201a4 and
  `msgContentsSizeChanged` 0x1fb68 are hooked. When the page declared an initial scale
  or a width, the contents width reported to the adapter is clamped to the layout
  width, so a page that overflows a little opens at its own scale instead of zoomed
  out. apple.com opens at 1.0. The bake doesn't check these offsets yet (it checks
  libWebKitLuna only): add a BrowserServer md5/prologue check before 3.4.0.
- csslower: `overflow:clip` (apple.com 4067 → 1024 px), attribute-selector themes
  (GitHub's colours and borders), theme islands (the dark header), rem/em media
  queries, sr-only `clip-path`, `:focus-visible`, the width-reserving `::before`
  trick, `display:contents` marker. Variables persist per origin across visits.
- dom.js: inline SVG on canvas (every GitHub icon), absolutely positioned flex
  children (Apple heroes), negative margins in flex items (GitHub nav row),
  `display:contents` (Apple's menu), `matchMedia`, `AbortController`; the layout
  passes read everything before writing (interleaving cost a relayout per element and
  blocked page JS for a minute).
- Results on d3a223af: GitHub org and repo pages render like desktop GitHub (header,
  tabs, buttons, file list, icons, README). The repo's About sidebar sits below the
  README (inline-style custom property, see README hard limits) and commit cells stay
  skeletons (module JS). apple.com: nav bar, heroes and text right; promo tiles stack
  (CSS grid). HN and Wikipedia unchanged. NPR's missing article images are the same
  with the committed csslower and no polyfill: not from this work, not yet looked at.
- Debug aids in the shim (debug file only): a page can log by inserting
  `<style>/*eslog:TEXT*/</style>`; viewport decisions are logged once per width.
  A long log line is cut at the first newline.

**CSS variables, layer 2 (2026-12-19):** component-scoped custom properties are
resolved by copies (README, csslower table). On GitHub's repo page this restored the
UnderlineNav's real behaviour: the "More" button is hidden unless the tabs overflow,
and with the wrap pass keeping the list's flex-grow, "Insights" shows. Output growth:
GitHub's sheets within budget; Apple's globalheader 160 → 184 KB.
**Layer 3 (2026-12-19):** values set at run time. csslower appends a table of the
declarations it couldn't resolve (cross-origin `cssRules` are null to page JS, checked
on all 21 GitHub CDN sheets); the shim queues it and runs `__eslRTq.push(…)` before the
next script the page compiles, and dom.js forces a compile with an empty `<script>`
on DOMContentLoaded, load and inserts. dom.js resolves per element (cycles invalid,
memoised per defining element) and writes `SELECTOR[data-eslrt="N"]` rules into one
sheet. Cost lessons from d3a223af: every sheet rewrite is a full GitHub restyle
(~1.4 s), so growth-only reruns wait 8 s after load and unchanged state is skipped; a
getComputedStyle wrapper slowed every layout read and was dropped; media are
evaluated directly (matchMedia's probe restyles the page per query). On GitHub's repo
page it writes 21 rules (PageLayout spacing); nothing visibly changes yet, because the
About pane's width only matters once the wrap pass honours flex-basis (next).
Heartbeat probes on GitHub die after ~15 s in about half the loads with the committed
polyfill too (BrowserServer idle, timers stop): not from this work, not yet understood.

**Flex-basis (2026-12-19, night): the About pane sits beside the README.** csslower
copies a flex basis into `-webkit-marquee-increment` (a marker getComputedStyle
reports) and keeps `-webkit-box-orient` on wrapping rules; dom.js lays a wrapping row
that fits out with floats (rigid children at their own width, growing ones at basis +
share). Lessons from d3a223af:
- A horizontal `-webkit-box` is a dead end for this: turning Primer's PageLayout row
  (or one of its 0-wide hidden copies) into one with a flexible width:100% child made
  534's box layout run for minutes; a forced layout never returned.
- Measuring a growing child at width 0 first was also too slow (README-sized content
  laid out 0 px wide); the growing ones float only once their width is known.
- The layer-3 resolver now runs at DOMContentLoaded/load directly, not on a timer
  (GitHub's timers fire late or never during a load), so the pane width is there
  when the layout pass measures.
- **WebKit 534 bug, inset shadows:** a rounded box with an inset box-shadow also
  paints an opaque copy of itself ~2× its width to the right (reproduced on a plain
  local page; square corners are fine). GitHub's file search box always did this, off
  the right edge until the row got narrower. csslower and the layer-3 writer drop
  inset layers.
- Checked against the committed polyfill: apple.com's iPhone heading over the nav
  (second screen) and the org page's "Loading…" are pre-existing. The timer stall is
  still not understood (debug-only shim hooks log `suspend/resumeActiveDOMObjects`;
  never called).

**apple.com nav (2026-12-20):** the fixed global nav had no background, so the
"iPhone" heading showed through it on scroll. Two bugs in layer 2's scoped copies,
both with a complex definer (`.globalnav-scrim #globalnav{--globalnav-background:…}`):
the copy for a rule on `#globalnav` came out `.globalnav-scrim #globalnav #globalnav`,
and a rule already on `.globalnav-scrim #globalnav` got the ancestor twice. A complex
definer is now matched by its last compound with its ancestors put in front, and a
rule that already ends in the definer is copied as is. The nav gets Apple's own
no-blur fallback, rgba(250,250,252,.92) (534 has no backdrop-filter).

**Address-bar suggestions (2026-12-20, bake.py):** stock URLSearch.js lists bookmarks,
then the 50 newest history matches newest first, so "webosarchive" offered deep
github.com/webOSArchive/... pages before webosarchive.org. CE fetches 200, merges them
with the bookmarks and ranks by where the text matches (host start, a label in the
host, anywhere in the host, then path/title; a typed path matches host+path),
bookmarks first, shallow URLs before deep ones, then recency. #fragment variants
collapse to the clean URL, and a host seen only through deep pages also gets its
origin. Tried on d3a223af (the device copy, original in cryptofs/eslower/URLSearch.js.orig).

**Next steps:** (1) ~~fix A~~ done; ~~the run-everywhere hook~~ done (GitHub repo
pages still to check); (2) the measuring pass on apple.com and homedepot.com to find their overflow; (3) a fix B
prototype in the shim; (4) the 16-site A/B. The measuring page and the YAP decoder were
throwaway; rebuild them as `tools/` scripts when this work starts.

### 3.2 More modern syntax

What es-lower already does: every **classic** script (external, inline and `on*=`)
goes through `v8::Script::Compile`, and SWC lowers it to ES5: arrows, classes,
`let`/`const`, destructuring, spread, template literals, optional chaining, async and
generators, class fields, BigInt literals (as calls). So the remaining gaps are
not ES6 basics but these:

1. **ES modules: the big one.** `<script type="module">` never reaches the compiler,
   because WebKit 534 doesn't know the type and skips it. Pages without a `nomodule`
   fallback come up blank (new reddit, archive.org, Mastodon). Also `import()`,
   `import.meta`, top-level `await`. Approach to prototype: the shim (or `dom.js`)
   finds module scripts, then fetches each module graph, lowers every module to a
   CommonJS-style function with SWC (`module: commonjs`), links them with a small
   loader in polyfill.js, and runs them in dependency order after the classic scripts,
   as `defer` would. Import maps too. Start with one site; measure the time cost.
2. **Regex syntax V8 2.5 can't parse:** lookbehind, named groups, `\p{…}` property
   escapes, the `v` flag. SWC lowers only some; one such regex literal throws out the
   whole file. Count them in the A/B failure logs, then add a pass that rewrites what
   can be rewritten (named groups → numbered plus a groups map) and turns the rest
   into a `RegExp` call that fails at run time instead of at parse.
3. **`eval` and `new Function`** skip lowering on purpose (feature detection). Some
   frameworks generate modern code through `new Function`. Measure how often it
   fails; if it matters, lower when the source contains modern syntax and the
   unlowered compile fails.
4. **Speed.** First visit costs about 4.5 s per MB of script, and every script compiles
   twice (open question from 3.3.0). Fix the double compile first; it is pure waste.

Native modern syntax in V8 2.5 (patching its parser) is not on the list: it would mean
rebuilding the engine every app shares.

### 3.3 Later, if there is room

- CSS layout regressions (weather.gov nav; the flex rows behind the zoom-out, which
  3.1 hides but doesn't fix); CSS Grid for simple track lists.
- Real `crypto.getRandomValues`/`randomUUID` from `/dev/urandom`, and
  `crypto.subtle.digest` through the ssl11 libcrypto, as native functions from the shim.
- Polyfills inside iframes and workers (reCAPTCHA's iframe failed).
- A small `Intl` subset; a KaiOS user-agent switch in Preferences (user-approved
  2026-12-13); WOFF2 fallback in csslower.

### Testing

The 16-site A/B again (before vs after), the es-lower test page, Help and System Updates
release notes, Atlas, and the user's app list (FeedSpider 2, Plex, MeTube, video player).
Each new native hook gets a bake-time prologue check, like the existing ones.

---

## Order

1. Wi-Fi step 1 (capture) and the Tier 1 ABI checks: both cheap, and they decide the
   rest.
2. Wi-Fi build and bench; Tier 1 builds in parallel.
3. Browser: the viewport trace and the module-loader prototype first.
4. Bake (everything finished, per the bake rule), fresh flash, `ce-test-full`, OTA from
   600207 and 600208, soak, then AT&T once Wi-Fi passes.

## Pre-bake checklist

Finished on main but not baked yet. Go through this with the user before the 3.4.0
bake (the bake rule: everything finished goes in; anything not wired is wired or
asked about first). Tick each one off once the bake output is checked for it.

- [ ] **Address-bar suggestions ranked** (0fb7857): bake.py patches
  com.palm.app.browser `source/URLSearch.js`. Check the baked file has
  `rankResults`; the OTA payload carries it as a changed rootfs file.
- [ ] **es-lower shim, 32-bit clock fix** (346d80b): polyfills stopped loading while
  the millisecond clock was negative (3.3.0 field bug).
- [ ] **es-lower run-everywhere hook + viewport fix B** (shim): BrowserServer offsets
  `msgLoadStarted`, `msgMetaViewportSet`, `msgContentsSizeChanged` need a bake-time
  BrowserServer md5/prologue check (the bake checks libWebKitLuna only).
- [ ] **es-lower csslower + polyfill** (through 6e75999): CSS variables layers 2-3,
  flex-basis rows, inset-shadow fix, complex-definer scoped copies. Rebuild the armv7
  csslower and polyfill.js from main; the shim's debug-only hooks stay off without the
  debug file.
