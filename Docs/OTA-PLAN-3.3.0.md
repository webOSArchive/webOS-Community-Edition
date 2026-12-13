# webOS CE 3.3.0: what ships and how it gets onto devices

Status 2026-12-13: **scope decided, nothing baked.** Version is **3.3.0** (never
"3.3"). It ships to existing devices by OTA, the same route that delivered 3.2.0;
a fresh Doctor for 3.3.0 comes from the same bake.

Decided by the user on 2026-12-13:
- the version is 3.3.0;
- the OpenSSL ClientHello change is in (the user tests apps heavily before GA);
- the password Show/Hide field is in;
- the kernel audio fix is in the OTA.

## 1. Scope

| # | Item | Where it is | State |
|---|------|-------------|-------|
| 1 | es-lower: modern JS and CSS in the browser, polyfills, the Modern Polyfills switch, the Facebook mobile site | packages/es-lower, bake tier (b6309ff) | packaged and wired into the bake; hand checks open (§3) |
| 2 | Bluetooth gamepad 1.3.0 (DualShock 4 v2, d-pad and stick, disconnects, reconnects) | AddToImage/PatchOrReplace/org.webosarchive.btgamepad_1.3.0_armv7.ipk | bake reads it (this commit); 1.1.0 removed |
| 3 | Kernel audio fix: UberKernel 3.0.5-93 plus the WM8994 FLL relock | packages/uberkernel-audiotest (2e2a9ca, b06846e) | passed listening steps 1-9; on a Preware feed for testers; **not in the bake yet** |
| 4 | OpenSSL: an honest modern ClientHello (Akamai and others stop blocking) | ../OpenSSL-legacyWebOS eded911 | **not packaged**; the libs live in several *-tls13 ipks |
| 5 | Password Show/Hide (Enyo patch 0018 from Lunacy) | Lunacy / SDK | **not started in CE** |
| 6 | Charger banner: "Third Party Charger Detected" | system/ PowerdService.js (fc70f8e, 29fc778) | committed, unbaked; test with a real non-HP charger |
| 7 | Calendar: Pop-up Alerts switch, two reminder fixes | 94e99bf | committed, unbaked |
| 8 | Time-zone data refresh | tools/tzdata | the standing pre-release step |

Out: apple.com and homedepot.com rendering, old.reddit.com login (shreddit wall),
reCAPTCHA (Facebook stops there for a flagged account). See
Docs/ES-LOWER-OTA-PLAN.md.

## 2. How it ships

The same route as 3.2.0, proven on hardware in November (OTA-HANDOFF.md):
1. bake one image with everything in §1;
2. fresh-flash it, run `ce-test-full.sh <mark>`;
3. `build/ota/make-payload.py` builds rootfs-diff payloads, one per origin;
4. sign the manifests in ../webos-update-exploration (committed; a push does not
   deploy, the user pulls onto the host by hand);
5. bench Install Now on test TouchPad C (tools/bench-server.py), then a lived-in
   device;
6. the user offers it to testers in releases.json, then to everyone (`"devices":
   "*"`, the string, never a list).

Origins: **600121** (3.2.0, every OTA'd and freshly flashed device) and the AT&T
image **600122** (its own bake and payload). Older origins (070, 105, 120) go
through 121 first unless the user wants direct routes again.

## 3. Per-item packaging notes

### 3.1 es-lower
- Rootfs cost 4.3 MB (shim plus xz seed); the helpers unpack to
  /media/cryptofs/eslower on boot. **AT&T has only about 31 MB free on / after the
  3.2.0 OTA**: measure the 600122 → new payload against that before building.
- The bake refuses a libWebKitLuna whose md5 or patched prologues differ.
- Hand checks still owed (they need a finger): tap the Modern Polyfills toggle;
  open a Help article; open the System Updates release notes. Atlas: the user
  reported it working.
- TEST-PLAN.md entries: draft them for the user to merge (the user edits that file).
- Device C carries a `debug` file in /media/cryptofs/eslower: remove it before any
  timing comparison.

### 3.2 Bluetooth gamepad 1.3.0
- The bake used to take 1.1.0 from AddToImage/NewApps; it now takes the highest
  version in PatchOrReplace. The baked files are the same two (the shim and the
  udev rule); 1.3.0's new `jail-input-block.conf` is applied only on the TouchPad
  Go, so the TouchPad's baked jail config keeps `mount ro /dev/input`.
- **Open question for the user:** that bind mount is the hazard 1.3.0 removed on the
  Go: deleting a PDK jail directory while it is mounted deletes the host's real
  /dev/input nodes (see memory: never rm a jail directory). Should the 3.3.0 bake
  use the mknod block on the TouchPad too? It needs a PDK-game test with a pad.
- Devices that installed 1.3.0 from the feed: its prerm keeps the image's shim if
  an OTA has replaced the live lib, so a later removal does not regress them.
- The package's description says the fix "will be built into webOS CE 3.2.1".
  Wrong number: fix it at the package's source when it is next built.

### 3.3 Kernel (the one new risk)
An OTA has never shipped a kernel.
- **Bake:** only `uImage` changes (vermagic is unchanged, modules stay). Add the
  audio-fixed uImage as a new UberKernel package version in PatchOrReplace, or a
  bake step that replaces `boot/uImage-2.6.35-palm-tenderloin` after the
  UberKernel tier. Record its md5.
- **Payload:** the rootfs tarball carries `./boot/`, so make-payload's diff picks
  up the new uImage. The ramdisk mounts the boot partition read-write on
  `/rootfs/boot` before PmUpdater runs (OTA-PLAN.md, `/boot` in the ramdisk), so
  the file lands on the real partition. Check /boot free space on 121 and 122.
- **Audio-test testers:** if the 3.3.0 kernel is byte-identical to the test
  package's (build #3, md5 07cf43b3…), removing the package afterwards would put
  the old kernel back. `ce-ota-finish` must `rm -rf
  /var/palm/org.webosarchive.kernels.uberkernel-tpce-audiotest/`; with no backup
  the package's prerm keeps the current kernel (checked in its prerm). Also decide
  whether to remove the package record itself, so Preware stops listing it.
- **Rehearsal before anything else, on test TouchPad C:**
  1. a payload carrying only the new uImage, by Install Now from the bench;
  2. confirm the kernel after the reboot (`/proc/version`, the FLL behaviour);
  3. a forced failure: a kernel that does not boot, recovered with `novacom boot
     mem://` of the known-good uImage (OTA-HANDOFF.md, the armed flash recipe);
  4. the audio-test tester case: install the test package, OTA, then remove the
     package; the kernel must stay.
- If the rehearsal is shaky, the kernel stays a Preware package for 3.3.0 and does
  not block the rest.

### 3.4 OpenSSL
- eded911 changes libssl/libcrypto 1.1, which several packages carry: browser-tls13
  (ssl11), curl-tls13 (curl11), mail-tls13 (ssl11mail), downloadmgr-tls13
  (ssl11dl), and the media TLS tier. Every ssl11 consumer is affected: app WebKit,
  mail, Download Manager, the media control plane.
- Rebuild those ipks in ../OpenSSL-legacyWebOS (the user maintains it; commit there)
  and drop them into PatchOrReplace. **Versions are the user's call** (no unasked
  bumps); the bake picks the highest version, and a same-version rebuild
  overwrites the same filename.
- The user's regression list before GA: FeedSpider 2, Plex, MeTube, the video
  player, mail accounts, Download Manager, plus whatever they add.

### 3.5 Password Show/Hide
- CE has never shipped a rebuilt Enyo core (`enyo-build.js`/`.css`); so far it only
  overrides `framework/lib/` files. Cherry-pick only 0018, not the rest of
  Lunacy's series, and merge it into CE's modified `credentials.js` and
  `CaptivePortalControl.js`. Check mojo/builtins too (memory:
  mojo-builtins-shadow-frameworks).
- Revealed, the field is `type="text"`: test on hardware that the keyboard and
  smartKey do not learn the revealed password.
- Hand to Lunacy only finished files (Lunacy takes finished files from apps/ and
  system/).

## 4. Order of work

1. Kernel rehearsal (§3.3), since it can change the plan.
2. In parallel: OpenSSL ipks (§3.4), Enyo 0018 (§3.5), the gamepad jail question
   (§3.2).
3. es-lower hand checks and TEST-PLAN entries; tzdata refresh.
4. Pre-bake review: list every finished-but-unbaked item and confirm with the user
   (a bake includes everything finished).
5. Bake (only when the user says so), fresh flash, `ce-test-full.sh`.
6. Payloads 121 → new and 122 → new (AT&T), signing, bench, lived-in device.
7. Release notes and KNOWN-ISSUES for 3.3.0; testers; GA after the user's app
   testing.
