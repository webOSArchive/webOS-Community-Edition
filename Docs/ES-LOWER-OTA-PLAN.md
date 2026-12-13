# es-lower in 3.3.0: the OTA plan

Status 2026-12-12: **packaged and wired into the bake; not baked.** Everything below
"Done" was run on test TouchPad C (c37f7a34, CE 3.2.0). What es-lower is and how it
works: [packages/es-lower/README.md](../packages/es-lower/README.md).

## What ships

| Where | What | Size |
|---|---|---|
| rootfs `/usr/lib/eslshim.so` | the shim, added to BrowserServer's `LD_PRELOAD` | 43 KB |
| rootfs `/usr/palm/eslower/seed/` | eslower, csslower, polyfill.js, xz-compressed; MD5SUMS; VERSION (content hash) | 3.6 MB |
| rootfs `/usr/palm/eslower/seed.sh`, `/etc/event.d/ce-eslower-seed` | the boot job that unpacks the seed into cryptofs | 3 KB |
| rootfs `/etc/event.d/browserserver` | stock job, `LD_PRELOAD` gains `/usr/lib/eslshim.so` | edit |
| rootfs browser `source/Preferences.js`, `source/BrowserApp.js` | the **Modern Polyfills** toggle, below Enable JavaScript | edit |
| `/media/cryptofs/eslower/` | the helpers (12 MB) and the cache (up to 48 MB), written on the device | — |

Rootfs cost **4.3 MB** (the unpacked helpers would have been 19.4 MB, more than half
of what a 4G TouchPad has free after the 3.2.0 OTA). Nothing goes in `/var` (62 MB, of
which the dev builds' cache was quietly using a third).

Source of truth: `packages/es-lower/prebuilt/` (the output of `package/make-seed.sh`,
committed, like `packages/smartkey/prebuilt/`). `bake.py` tier "es-lower" (7c) copies
it and edits the job; the stock job is pre-read, and the edit fails the bake if the
`LD_PRELOAD` anchor ever changes. The same tier serves the AT&T image.

## How it reaches a device

| Path | What happens |
|---|---|
| OTA 3.2.0 → 3.3.0 | `make-payload.py` diffs the images, so the five files and the job edit ride in the payload like any rootfs change. Nothing in `ce-ota-finish` changes. First boot on 3.3.0: `ce-eslower-seed` finds no copy in cryptofs and unpacks it |
| Doctor flash | the same files are in the image; the first boot unpacks |
| Full Erase | wipes cryptofs; the next boot unpacks again from the rootfs seed |
| Later OTA with new helpers | new seed, new VERSION; the next boot replaces the helpers (by rename) and drops the old cache |
| Cryptofs away (USB drive mode, or before it is writable on boot) | the shim passes pages through untouched and records nothing as failed |

The job runs on the same three triggers as `ce-cryptofs-seed` (`stopped finish`,
`first-use-finished`, `started LunaSysMgr`). It probes for a real write, because
cryptofs is listed in `/proc/mounts` ~100 s before it accepts one. It checks MD5SUMS
before writing VERSION and logs to `/var/log/ce-eslower-seed.log`. When the copy is
current it costs 50 ms.

## Done (device C)

- **Layout as shipped**, installed by `tools/install-dev.sh` from the same
  `make-seed.sh` output: the seed unpacked and verified, and `/` went from 43 to 59 MB
  free after the dev-only files came off it.
- **Boot path:** real reboot with `/media/cryptofs/eslower` deleted. The job waited
  for cryptofs, unpacked and verified everything, 40 s from start to finish.
- **Self-heal:** helpers deleted with VERSION left in place; the next run noticed and
  unpacked.
- **Pass-through:** helpers missing. The test page and GitHub loaded, BrowserServer
  stayed up, no cache entries and no remembered failures.
- **Device xz:** `/usr/bin/xz` turned out to be xz-embedded's mini decoder (stdin to
  stdout, no options, CRC32 only, preallocated dictionary). The seed is made with
  `--check=crc32 --lzma2=dict=1MiB`. A normal `.xz` reads as "File is corrupt" there.
- **Size:** helpers built `opt-level = "s"`. eslower went from 15.8 to 9.0 MB with the
  same output and speed. `"z"` was 7.6 MB but 30% slower.
- **Shipped behaviour:**
  - the `probe.js` hook is gone: any file in a luna-writable directory would have run
    in every page;
  - the `csstest` and `cssdebug` hooks are gone;
  - uncaught-error logging and stack capture only with a `debug` file present;
  - log capped at 128 KB;
  - helper limits of 5 s per stylesheet and 30 s per script (was 60 s for both);
  - CSS cache keys no longer churn between visits.
- **Test page:** syntax-and-apis.html all PASS on the shipped layout. BBC and GitHub
  render as before.
- **Bake check:** the bake now refuses a libWebKitLuna whose bytes at the hook's
  offsets differ from what the shim expects (offsets read from `eslshim.cc`). Without
  it, a rebuilt WebKit would turn CSS lowering off silently.

## The off switch: Preferences > Modern Polyfills

Added 2026-12-12 at the user's request: on by default, right below Enable
JavaScript. It is a system preference, `ceModernPolyfills`, set through
systemservice like the Flash toggle beside it, and listed in BrowserApp's system keys
so the toggle shows the stored state. The shim reads it from
`/var/luna/preferences/systemprefs.db` (world-readable) through the device's
libsqlite3, again only when that file changes. A missing key means on; `false`
switches off scripts, polyfills and stylesheets. The change applies to the next page
load with no restart, and the CSS hook stays installed either way. A Full Erase
resets it to on. `/media/cryptofs/eslower/off` still works as a second switch.

Checked on device C by screenshot:
- the toggle shows ON with no key stored;
- after `setPreferences {"ceModernPolyfills": false}` it shows OFF, and the test page
  fails like stock 3.2.0;
- back to true, every check passes again.

The tap itself was not exercised: TouchPad touch input goes through hidd, so it
can't be synthesised over novacom. The tap calls the same stock code path the Flash
toggle uses, but one tap by hand belongs in the regression pass.

## Smoke test (2026-12-12, after the toggle)

GitHub repo page, BBC and Wikipedia render with lowering on, and the Help app opens.
BrowserServer: no crashes. The two respawns in the log are its normal "last client
disconnected" exits.

## 16-site A/B (CSS lowering off vs on, scripts lowered in both)

| Result | Sites |
|---|---|
| Better | Amazon (broken → a real storefront), Wikipedia, GitHub, Reddit, NPR (columns), BBC |
| Same | Hacker News, Google, webosarchive.org; archive.org and Mastodon blank either way (scripts) |
| Worse | weather.gov (nav collapses into a column), apple.com and homedepot.com (render zoomed out) |

The zoom-out on Apple and Home Depot is probably the same cause as GitHub's: a row
that no longer shrinks. Before 3.3.0, find out whether a cheap rule fixes those three,
or accept them with the toggle as the way out.

## Facebook (2026-12-12)

m.facebook.com refused the TouchPad by user agent ("not available on this browser").
The user OK'd a spoof for Facebook only ("facebook is evil, if spoofing is
necessary, i'm good with that. just want the mobile site."). The shim hooks
`WebKit::FrameLoaderClient::userAgent(const KURL&)` (0x724e38, prologue checked
here and by the bake). For facebook.com and fbcdn.net it answers with a KaiOS
phone's string; every other site keeps the TouchPad's. Off with Modern
Polyfills. A file `ua-facebook` in the eslower folder replaces the string, for
trying others.

| String tried | Result on device C |
|---|---|
| old iPhone (iOS 9) | m.facebook.com, but a narrow, broken column, even with lowering off |
| Android 4.4 | mbasic.facebook.com, the same broken column |
| **KaiOS 2.5** | a proper mobile login page |

The Log In button was invisible (white on white): its blue box is a `:before` sized
only by `inset`, which WebKit 534 lacks. csslower now expands `inset`,
`inset-block` and `inset-inline` (the last was coming out as an invalid `-left`).
Still untested: logging in and using the site. That needs an account, so it's the
user's test.

2026-12-13: the user logged in; the two-step verification page came up blank. Every
m.facebook.com page starts with an inline loader that tests
`el.dataset instanceof window.DOMStringMap`. WebKit 534 has no DOMStringMap, so V8
threw ("Expecting a function in instanceof check") and the loader died. dom.js now
defines `DOMStringMap` as a function, and the dataset polyfill returns instances of
it. The error is gone from the login page; the verification page itself needs the
user's account to re-test. The user later added that they're fine spoofing KaiOS
in general (it descends from Firefox OS, which webOS was close to), even as a
browser setting.

Later on 2026-12-13, with a test account the user supplied, the verification page
was still blank. Four separate faults, each now in the polyfill:
1. **Prototype pollution through generators.** Facebook "polyfills" iterator helpers
   by assigning `drop`, `map`, `filter`, ... to the prototype of each iterator type it
   finds, including a generator's. Our lowered generators (`_ts_generator`) were
   built on `Object.prototype` when no global `Iterator` existed, so those methods
   became enumerable on every object and BigPipe's `for...in` over pagelet content
   failed ("Root element drop is missing"). fixes.js now defines a global `Iterator`
   whose prototype is the shared iterator prototype.
2. **No load events on `<link rel=stylesheet>`** (they arrived in WebKit 535).
   Facebook's CSSLoader, told `loadEventSupported: true` for KaiOS, waited forever,
   and the pagelet was never displayed. dom.js polls `link.sheet` and fires
   `load` (or `error` after 20 s).
3. **No `history.replaceState`/`pushState`.** The renderer threw inside React, which
   swallowed it. Both are now in dom.js (state kept; only hash changes applied), with
   `reportError` so React's uncaught errors reach the log.
4. **No `location.origin`** (reCAPTCHA component). Added.
Also `navigator.sendBeacon`. After these the page renders; for the test account it
is a reCAPTCHA Enterprise check (probably triggered by the repeated test logins),
and Google's reCAPTCHA script itself still fails in its iframe ("Cannot read
property 'fill' of undefined", in its own polyfill installer). Not pursued: whether
the user's own two-step screen works needs their login.

**old.reddit.com login: not feasible for now.** Logged out, every old.reddit.com
page is a login wall served by the new "shreddit" app: ES module scripts, custom
elements, shadow DOM and reCAPTCHA. WebKit 534 never runs `type="module"`, and the
user agent makes no difference (TouchPad, KaiOS, Firefox 52 and IE 9 all get it).
The classic `/api/login` endpoint now redirects to the same wall.

## Before the 3.3.0 bake

1. **Regression pass on the device** (nothing is proven until these are looked at):
   - 16-site A/B, CSS on vs off: running; results go in the README;
   - the three stock apps with a web view, which all go through BrowserServer: the
     browser, **Help** (articles), and **System Updates** (its release-notes view: the
     OTA path itself);
   - third-party web-view apps, Atlas first; the user to name the rest;
   - one session of ordinary browsing for crashes (`/var/log/messages`, rdxd reports
     for BrowserServer).
2. **The three regressions** above (weather.gov, apple.com, homedepot.com): fix or
   accept.
3. ~~**Helper aborts leave crash reports.**~~ Fixed 2026-12-12. Five
   "eslower SIGABRT" reports (`RDXD16`–`21`) came from the A/B: the helpers were
   built with `panic = "abort"`, so every panic became a SIGABRT for rdxd. Now:
   - both helpers build with `panic = "unwind"`, catch the panic and exit 1;
   - the work runs on a 256 MB-stack thread (virtual, so it costs only the pages
     touched), and input nested deeper than 20000 is refused up front, because a
     stack overflow can't be caught;
   - the shim logs the helper's stderr, one line, after `lower-failed`, and with
     `debug` on it keeps the failing input as `cache/<key>.failed.js` (or `.css`).

   Checked on device C: forced panics in both helpers, a 200000-deep input, and a
   page with a syntax error each give exit 1 and no new report (5 before, 5 after).
   A 20000-deep input still lowers, in 0.24 s. The scripts that aborted in the A/B
   lower cleanly today, so the reason for those aborts is lost; the next one will
   be in the log. Cost: `/` grows from 3.8 to 4.3 MB (unwind tables).
4. **Test-plan entries** for TEST-PLAN.md, below, for the user to merge (that file
   is edited alongside).
5. **KNOWN-ISSUES / release notes:** what stays unsupported. CSS Grid (falls back to
   block flow), `:has()`, `@container`, Proxy-based frameworks (Vue 3, Alpine 3),
   Intl, `window.crypto`. Very heavy sites (The Verge) are slow. The first visit to a
   site pays for lowering: GitHub ~3.6 s, then cached.
6. **The OpenSSL ClientHello change** (OpenSSL-legacyWebOS eded911) is a separate
   item: still waiting on the app list (FeedSpider 2, Plex, MeTube, the video
   player) if it is to ride the same OTA.

## Proposed TEST-PLAN.md entries

- Fresh flash: after OOBE, `/var/log/ce-eslower-seed.log` ends "unpacked <hash>";
  `/media/cryptofs/eslower` holds eslower, csslower, polyfill.js, VERSION.
- OTA from 3.2.0: the same on the first boot after the update.
- Full Erase: the same on the next boot.
- Browser: the test page (packages/es-lower/tests/syntax-and-apis.html) all PASS;
  github.com repo page styled (horizontal nav, file list in a box, README styled).
- USB drive mode with a browser card open: browsing continues unlowered; leaving USB
  mode, lowering resumes without a restart.
- Browser > Preferences: "Modern Polyfills" sits below Enable JavaScript and is ON.
  Tap it OFF and reload the test page: it fails like 3.2.0. Tap it ON and reload: all
  PASS.
- Help and System Updates' release notes display normally.

## Risks

| Risk | Mitigation |
|---|---|
| A lowered page is worse than the unlowered one | The A/B shows which sites do better or worse. The off switch covers the rest; per-site exceptions are a later option |
| The hook crashes BrowserServer on some page | The job respawns. A shim fault would repeat on that page: the off switch. A hotpatch OTA can drop the `LD_PRELOAD` entry |
| cryptofs is world-writable (mode 777, no owners) | Same trust as every installed app, which also live there and run with more privilege. The helpers only ever read page text and write CSS/JS |
| First visit is slow on heavy sites | Limits of 5 s per stylesheet and 30 s per script, then the original is used and remembered. Cached visits are fast |
| A later WebKit change moves the hook | The bake check stops the build |

## Not in 3.3.0

CSS Grid translation for simple track lists (GitHub's file list and sidebar), the
GitHub zoom-out, a static libWebKitLuna patch in place of the load-time one, the
double script compile, and keeping failing inputs for debugging.
