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
| 3 | Kernel audio fix: UberKernel 3.0.5-93 plus the WM8994 FLL relock | packages/uberkernel-audiotest (2e2a9ca, b06846e) | passed listening steps 1-9; baked from 600123 (prebuilt uImage, d88efd6) |
| 4 | OpenSSL: an honest modern ClientHello (Akamai and others stop blocking) | ../OpenSSL-legacyWebOS eded911 | browser-tls13 1.1.2 + curl-tls13 1.0.1 rebuilt with eded911's libssl, same versions (OpenSSL repo 7ececf8, local; a feed release needs a bump); baked from 600124. Plus f6ebc14 (repo 46f45f5, local): certificates installed with Certificate Manager are found again (0.9.8-hash links; self-signed and private-CA mail servers failed since 3.2.0); baked from 600126 |
| 5 | Password Show/Hide (Enyo patch 0018 from Lunacy) | system/ (Enyo core + Wi-Fi, passcode, accounts, captive portal); first use's five password fields via build/community-firstuse/oobe/Signin-oobe.patch (baked from 600127) | baked from 600124; renders on device C; tap test and the smartKey check open |
| 6 | Charger banner: "Third Party Charger Detected" | system/ PowerdService.js (fc70f8e, 29fc778) | baked from 600123; test with a real non-HP charger |
| 7 | Calendar: Pop-up Alerts switch, two reminder fixes | 94e99bf | baked from 600123 (ipk rebuilt at 3.2.0) |
| 8 | Time-zone data refresh | tools/tzdata | skipped for 3.3.0 (user, 2026-12-13) |
| 9 | App Catalog 6.4.0 (was 6.3.3000) | AddToImage/PreInstall/com.palm.app.enyo-findapps_6.4.0_all.ipk | baked from 600126; a preload installs on first boot only, so OTA devices need their own route |
| 10 | First-boot status race (a fresh flash lost 1-2 of the 14 CE status stanzas; 600126 lost Calculator and ntpdate-sync) | bake.py (preware-seed.sh lock + `check`; the seed job checks all 14), ce-ota/ce-preload-versions.sh (same lock) | baked from 600127; lock proven on device C (6/6 lost without it, 0/10 with); confirm with a fresh flash |
| 11 | Preware offered "Photos & Videos" 3.2.0 as an update for ~85 s after first use (600127: the staged 3.0.8001 stood until app-install's notification tail ended) | ce-ota/ce-preload-versions.sh, bake.py | waits on ipkg only, 3 s passes until app-install exits; proven on device C (recorded in 2 s, re-applied after a simulated overwrite); baked from 600128 |
| 12 | About: MAGQ credited (bold) | deviceinfo/about (a303eb2) | baked from 600128 |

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

**AT&T (user, 2026-12-13): no AT&T bake until the Wi-Fi image is 100% done and
tested.** Wi-Fi image: 600207 (`webosdoctorp330hstnh-ce-600207.jar`; 600128 + the OTA origin lists for 600121/600122, step_kernel and feed_btgamepad; marks jump to 6002xx, user 2026-12-13); 600128 passed 188/0; 600127 passed 188/0, app SSL checks clean; 600125 passed 185/0 and its hand tests; 600126 186/1 (the status race, fixed in 600127).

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
- The bake takes the highest gamepad version in PatchOrReplace (1.3.0). Same
  two baked files (the shim and the udev rule).
- **Safe game mount (user, 2026-12-13): the TouchPad uses the mknod block too.**
  The bake splices the package's own `jail-input-block.conf` (jailer `mknod` for
  event3-9, mode 666) after `mkdir /dev` in /etc/jail_pdk.conf, instead of 1.1.0's
  `mount ro /dev/input` bind mount (deleting a jail directory while that is
  mounted deletes the host's real input nodes).
- Game ports add the bind mount back in their postinst unless `grep -q "mount ro
  /dev/input"` matches (Commander Keen 1.6.0 does). The bake adds a comment line
  carrying that string, so they leave the file alone. Hardware check on device C,
  2026-12-13: Keen's postinst left jail_pdk.conf unchanged; Keen launched and drew
  normally; its jail had event3-9 nodes; no /dev/input bind mount in /proc/mounts.
  **Still owed: a real controller in Keen** (the user's DualShock 4). Better
  long-term: update the game postinsts to stop patching jail_pdk.conf.
- An OTA'd device gets the whole new jail_pdk.conf, so lines a game added earlier
  disappear with the update.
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

## 4. Space on / (hard limit: under 90% used)

The user, 2026-12-13: if / goes past 90% used, the device throws an error
constantly. "We must not do that." (Memory had said the storage alert watches
/media/internal; the user's firsthand account wins.)

Today (/ is 572 MB on a TouchPad):
- Wi-Fi TouchPad on 3.2.0: about 62 MB free, 89% used. Device C with the es-lower
  dev install: 59 MB free, df shows 90%.
- AT&T TouchPad after the 3.2.0 OTA: 31 MB free, 94%. **Already over.**

90% used means at least 57.2 MB free. 3.3.0 adds about 4.3 MB (es-lower) plus
small items, so it has to **free** room, not just avoid growth. Target: 15% free
(86 MB) on both models after the update, with the payload's own space check
(growth + largest file + 8 MB) passing on the AT&T.

Largest items on / (device C, du):

| Item | Size | xz, 1 MiB dictionary | Notes |
|---|---|---|---|
| /usr/palm/ce-seed/cryptofs (synergy-runtime, synergy-glibc) | 32.0 MB | 8.3 MB | CE's own seed, unpacked to cryptofs; the same xz-seed pattern es-lower uses. **Best candidate: about 24 MB back.** |
| /usr/lib/luna/customization/copy_binaries (ringtones, wallpapers) | 28.7 MB | 27.4 MB | needed for Full Erase; already compressed formats |
| /usr/palm/smartkey | 27.2 MB | 5.0 MB | read at run time; would have to move to cryptofs like es-lower's helpers |
| /usr/palm/ipkgs (staged preloads) | 23 MB | (already gzip) | |
| Messaging emoji images | 10.8 MB | 4.0 MB (images dir 6.5 MB) | |
| libcurl duplicates (curl11/ssl11, ssl11dl/ssl11mail) | 1.0 MB | | hard links or one copy when the OpenSSL ipks are rebuilt |

Projection (used = 572 MB minus free; 3.3.0 adds about 4.3 MB):

| | 3.2.0 now | 3.3.0 as is | + xz ce-seed (-23.7 MB) | + smartKey to cryptofs (-22 MB) |
|---|---|---|---|---|
| Wi-Fi TouchPad | 89.2% | 90.0% | **85.8%** | 81.9% |
| AT&T TouchPad | 94.6% | 95.3% | 91.2% (still over) | **87.3%** |

So the ce-seed alone fixes the Wi-Fi TouchPad but not the AT&T; the AT&T needs
both. The AT&T numbers come from one device (6863778a, a daily driver: read only).

**Decision (user, 2026-12-13): both, on both models.** Built (not baked yet):
- `bake.py pack_cryptofs_seed()`, the bake's last step, packs everything under
  /usr/palm/ce-seed/cryptofs into `cryptofs.tar.xz` (xz, 1 MiB dictionary, CRC32,
  which the device's mini decoder reads) plus `cryptofs.list` (md5, size, path per
  file), then deletes the tree. The tree now also holds smartKey's `skd/*.skd` and
  `hunspell/{en,de,fr,es}.{dic,aff}` under `smartkey/`. / keeps a symlink per
  file at the old path (per file because a payload cannot turn a directory into a
  symlink; stock's `hunspell/basicGrammar.aff` stays a real file).
  Measured from device C's files: 62 files, 58.5 MB → 13.1 MB. **Net -45.6 MB on
  /**, about 82% (Wi-Fi) and 87% (AT&T) after the 3.3.0 additions.
- `ce-cryptofs-seed`: a fresh flash unpacks the tar over cryptofs. Every run
  checks each listed file's size and, if any are missing, unpacks again to the
  side and copies just those. The settled fast path also checks that every listed
  file exists. After any unpack it restarts SmartKeyService, which loads
  dictionaries only at start (its job respawns it with no limit).
- `ce-ota-finish step_seed`: unpacks to /media/cryptofs/.ce-ota-seed and runs the
  same per-file rules there; also restarts SmartKeyService when it placed smartKey
  files. `make-payload.py finish-list` reads `cryptofs.list` from 3.3.0+ images,
  for the OTA after this one.
- `ce-test-full.sh` checks every listed file's md5 in cryptofs, that the tree is
  gone from /, and that the dictionaries are symlinks.
- **Cost:** no auto-correct until the seed lands after first use (the OOBE has
  none). On a TouchPad the full unpack takes 37-54 s.

Hardware check on device C (3.3.0 layout hand-built from its own files, then put
back): restore path (13 smartKey files missing) restored them in 70 s, and the
service came back with `en.skd`; fresh path (no flag) gave 62/62 md5 matches in
37 s; `step_seed` placed 13, left 49 alone, removed its staging dir. All three
times `teh` → `the` (auto-accept) answered. busybox tar unlinks before writing,
so programs running from a seed file keep their old copy (the old `cp -rf`
truncated in place).

Still to check on the bake: the payload's peak space during install (preinst
unlinks the 26 MB of smartKey files before tar writes the 13 MB seed, and the old
32 MB tree goes in postinst), and the AT&T's 15% target, which the 87% misses by
about 13 MB (the next levers: Messaging emoji images, AT&T-only removals).

## 5. Order of work

1. Kernel rehearsal (§3.3), since it can change the plan; space plan (§4).
2. In parallel: OpenSSL ipks (§3.4), Enyo 0018 (§3.5), the gamepad jail question
   (§3.2).
3. es-lower hand checks and TEST-PLAN entries; tzdata refresh.
4. Pre-bake review: list every finished-but-unbaked item and confirm with the user
   (a bake includes everything finished).
5. Bake (only when the user says so), fresh flash, `ce-test-full.sh`.
6. Payloads 121 → new and 122 → new (AT&T), signing, bench, lived-in device.
7. Release notes and KNOWN-ISSUES for 3.3.0; testers; GA after the user's app
   testing.

## 6. Status, 2026-12-13: Wi-Fi OTA live for one device, soak before GA

- **Image:** 600207 (`webosdoctorp330hstnh-ce-600207.jar`, sha256 31cc2c52…). Fresh flash on
  c37f7a34: `ce-test-full.sh` 188/0.
- **OTA 600121 → 600207:** payload `ce-ota-600121-600207.ipk` (27.3 MB, sha256 f6f73e63…),
  manifest `600121-600207` signed and deployed; `releases.json` on the host offers it to
  d3a223af only. Ran through production on d3a223af: Install Now 16:03, ramdisk 16:04,
  3.3.0 at 16:06:58, `ce-ota-finish` "finished and verified" 16:08:53. Kernel is 3.3.0's
  (07cf43b3, audio fix: the first kernel delivered by OTA); the gamepad package's saved
  shim was refreshed to 3.3.0's; / went 89% → 82% (104 MB free). Suite 182/2, both from the
  device's history (crash reports dated Dec 9–12; Preware's btgamepad in status).
- **Soak:** the user daily-drives d3a223af (OTA'd) and c37f7a34 (flashed) for a while. With
  no major issues, GA as a Christmas present: change the entry to `"devices": "*"` on the
  host. Nothing else to build for GA.
- **Fixed on the way (all committed):**
  - `make-payload.py` cd53dd5: `space.rootfs_growth` is the PEAK growth floored at 0.
    3.3.0 frees room (net −42 MB); OTA Ready 3.0.0 refuses a negative figure as "manifest
    not understood" and offers nothing. `sign-manifest.py` (exploration 36ccd08) now
    refuses what field clients refuse.
  - `ce-ota-finish`: origin lists for 600121/600122, `step_kernel` (drops the audio-test
    package's stale kernel backup), `feed_btgamepad` (f6e3083; refreshes the gamepad
    package's saved shim).
  - OTA Ready 3.0.1 (published by the user): battery minimum shown as 50% not 0.5%;
    Install Now waits for a battery reading (an unknown level skipped the 50% check and
    armed at 27%).
- **Open, not blocking:** `ce-ota-finish`'s seed step logs "kept the device's own" for a
  file `ce-cryptofs-seed` is writing at the same moment (both unpack the same 3.3.0
  dictionaries; the result is correct). Wording/lock follow-up only.
- **AT&T 3.3.0 (2026-12-15, after the user's Wi-Fi soak):** bake **600208**
  (`CE_VARIANT=att` of the 600207 tree; `webosdoctorp330hstnhatt-ce-600208.jar`, sha256
  e4bd692a…; the Doctor skips the modem as in 600122). OTA **600122 → 600208**:
  `ce-ota-600122-600208.ipk` (27.4 MB, sha256 3f57ee15…), converges over 22013 members,
  net −42.0 MB on / (peak growth 0; the client needs largest file 13.4 MB + 8 MB free).
  The 4G that had 31 MB free should end near 73 MB (~87%). Manifest signed in
  ../webos-update-exploration (3a770a8).
  **Ran through production on 6863778a, 2026-12-15:** finished and verified 05:39; 600208,
  kernel 07cf43b3 (audio fix), AT&T packages kept, / 94% → 87% (71.8 MB free), Calendar
  reinstalled. No-downgrade test: App Catalog 6.5.0 RC installed first; after the OTA it
  stayed 6.5.0 (ipkg and appinfo) with 6.4.0 staged: app-install never installs a staged
  version lower than the recorded one, and ce-ota-finish ignores renamed staged ipks.
  `ce-test-full.sh 600208` on the updated device: **185 PASS / 0 FAIL**
  (`scripts/results-600208-ota.txt`; the 3 video self-test checks skipped, no clip).
- **Fresh flash of 600208 on the 4G (2026-12-15):** first use done, seed 14 of 14,
  App Catalog 6.4.0, / 87% (73.6 MB free); `ce-test-full.sh` **185 PASS / 0 FAIL**
  (`scripts/results-600208.txt`; the 3 video self-test checks skipped, no clip).
  AT&T 3.3.0 is proven both ways.
- **Direct 3.1.0 → 3.3.0 (600070 → 600207), tried 2026-12-15 on device D: does NOT work
  as shipped.** The payload converges and the update finished and verified (/ 82%, kernel
  07cf43b3, Calendar reinstalled, App Catalog 6.4.0), but `ce-test-full.sh 600207` gave
  178/9 (`scripts/results-600070-600207-ota.txt`): Email, Music and Photos keep their 3.1.0
  code. Cause: `step_apps` matches each staged ipk's md5 against **every**
  `finish/from-*.list`, not just the device's origin. 3.3.0 stages Clock, Email, Music and
  Photos byte-identical to 3.2.0's, so their md5s are in `from-600121.list`, and a 3.1.0
  device reads as "already had this file" and is skipped. Only Calendar (changed again in
  3.3.0) was reinstalled. Routes from 121 and 122 are unaffected (their own list is the
  one that matches). Fixing it needs a new bake (the script is part of the image); until
  then 3.1.0 devices take two hops (070 → 121 → 207). Manifest 600070-600207 was signed
  (exploration ba60fdd) and then removed (8921216); D is reflashed.
- **Two hops 600070 → 600121 → 600207 on device D (2026-12-15), the GA path for 3.1.0
  devices:** both through production with OTA Ready 3.0.1 (the second started by the
  daemon's own `ack` + `install` commands over novacom, the user away). Hop 1 reinstalled
  Photos, Clock, Email, Calendar and Music, / 89%; suite 174/8, all 8 the 3.3.0 checks a
  3.2.0 device lacks. Hop 2 reinstalled Calendar, kernel 07cf43b3, / 82% (105 MB free);
  `ce-test-full.sh 600207` **185 PASS / 0 FAIL**
  (`scripts/results-600070-600121-600207-ota.txt`; video self-test skipped, no clip).
- **Still to do:** release notes and KNOWN-ISSUES for 3.3.0.
