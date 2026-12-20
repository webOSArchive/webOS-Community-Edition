#!/usr/bin/env python3
"""
bake.py — generate build/overlays/full-ce/ : the COMPLETE CE Doctor overlay.

EVERYTHING IS BAKED. Every app, patch and file is placed at its FINAL rootfs
path at build time, so the device is fully installed the moment the flash lays
down — no staged ipks, no first-boot install, no postinst machinery. Each ipk's
postinst file-effects are REPLAYED here on the build host (we can't run the ARM
postinsts, and they write to absolute system paths anyway), then the harness
regens md5sums and integchecks the result.

Inputs come from <project>/AddToImage/ (the user's statement of intent):
  PatchOrReplace/  ipks that fix or replace an existing system component
  NewApps/         brand-new apps to pre-install
  OOBE/            the firstuse replacement app (consumed by the community-
                   firstuse overlay, which this script regenerates as its base)
  Media-Internal/  static content for /media/internal (delivered via the stock
                   customization copy_binaries mechanism at first boot — the
                   media partition survives Doctor flashes, so first-boot copy
                   is the only route; this is exactly how HP shipped wallpapers)

Tiers (hard order — browser lays down /usr/lib/ssl11 that the rest need):
  1. browser-tls13     -> /usr/lib/ssl11 OpenSSL 1.1.1w stack + RPATH'd BrowserServer
  2. downloadmgr-tls13 -> /usr/lib/ssl11dl libcurl + RPATH'd LunaDownloadMgr
  3. luna-tls13        -> LunaSysMgr upstart env, media-pipeline/setcpushares wrappers
  4. mail-tls13        -> /usr/lib/ssl11mail stack + mojomail launcher env + ECDSA cnf
  5. mojomail-imap-tagfix -> one-byte IMAP-tag patch to /usr/bin/mojomail-imap
  6. LunaCE            -> prebuilt LunaSysMgr binary + launcher3 tab images
  7. App Catalog       -> BAKED to /usr/palm/applications (stock staged ipk removed)
  8. Maps 4.0.1        -> BAKED to /usr/palm/applications (stock staged ipk removed)
  9. core-apps suite   -> the community *-overwrite ipks (accounts,
                          messaging, phone, chatthreader, service.accounts,
                          contacts.linker, contacts.plugin.messaging,
                          enyo-accounts, enyo-contactsui, messaging.library,
                          luna-systemui) replayed at their final rootfs paths:
                          dest.txt + payload.tar.gz (or files.txt surgical
                          mode), preserve.txt = stock wins, symlinks.txt,
                          db8-kinds/-permissions -> /etc/palm/db (replacing the
                          stock member with the same basename, wherever it is)
 9b. Synergy generic   -> imlibpurpleservice runtime + libpurple 2.14 baked at
                          real paths; cloud-auth/docviewer as rootfs apps;
                          cryptofs-only pieces (synergy-glibc, synergy-runtime,
                          purple plugins — the bind-mount contract connectors
                          rely on) seeded once per flash from
                          /usr/palm/ce-seed/synergy by ce-synergy-seed;
                          device-setup replays (PmBtEngine + webkit-webm byte
                          patches, mediastream reroute, Thai font, gst codecs,
                          bt-a2dp-fix, QuickOffice/Photos staged-ipk repack)
                          and the skype/legacy-IM/google-legacy retire lists
 10. help-redirect     -> Help app repointed at help.webosarchive.org
 11. rootcertsupdate   -> full trust-store replay: trustedcerts dir, hash links,
                          ca-certificates.crt bundle, calinks.tgz (host openssl,
                          -subject_hash_old to match the device's OpenSSL 0.9.8)
 12. UberKernel        -> /boot kernel + shipped /lib/modules subset
 13. Preware           -> PRELOAD staged in /usr/palm/ipkgs; its own postinst
                          installs the ipkgservice binary, dbus/ls2 and upstart
                          at first boot. Feed seeding is replayed AFTER first
                          use by ce-cryptofs-seed (first-use re-initializes
                          cryptofs and wipes what the postinst wrote), which
                          also seeds ipkg STATUS stanzas for Govnah + Synergy
                          so Preware shows them as installed — USB/BT
                          deliberately stay unlisted
 14. USB settings      -> BAKED app + service + /usr/bin daemons + upstart + roles
 15. BT gamepad        -> shim lib + udev rule + jail/bluetoothtab/upstart patches
 15d. Videos          -> BAKED player + com.palm.app.videoplayer host + Photos hand-off
 15e. Media TLS       -> libcurl souphttpsrc in /usr/lib/gstreamer-0.10, stock plugin removed
 15f. Calculator      -> BAKED rootfs app (stock staged preload removed)
 16. Media-Internal    -> /usr/lib/luna/customization/copy_binaries/media/internal
 17. remove HP preloads (kindle/facebook/youtube) via early upstart job
 18. version string    -> "webOS CE <CE_VERSION>", plus a same-length "HP webOS " ->
                          "webOS CE " literal patch in the four binaries that
                          prefix-strip com.palm.properties.version (LunaSysMgr,
                          libWebKitLuna, media-pipeline.real, mediaserver) so
                          platformVersion and the UAs parse to bare "3.1.0"

Rollback-only backups (*-orig) are DROPPED everywhere: a CE device recovers by
re-Doctoring (locked decision). The *.real exec targets ARE kept (wrappers exec
them, so they're functional).

Usage:  python3 bake.py        (from build/full-ce/)
"""
import glob
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import struct
import sys
import tarfile
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))          # build/full-ce
sys.path.insert(0, HERE)
import hp_wording  # noqa: E402  (HP's name out of the wording; tier 19z)
BUILD = os.path.dirname(HERE)                               # build
PROJ = os.path.dirname(BUILD)                               # webos-doctor-ce
SIBLINGS = os.path.dirname(PROJ)                            # ~/Projects

# ---- OEM variant ------------------------------------------------------------
# HP shipped two 3.0.5 TouchPad Doctors and they are the SAME BUILD, one minute
# apart: Nova-HP-Topaz (BUILDMARK 528667, webosdoctorp305hstnhwifi.jar) and
# Nova-ATT-Topaz (528668, ...att.jar) for the AT&T 3G TouchPad -- the device's
# own token says ProductName=TOPAZ_3G, PRODoID=HSTNH-I30C; "4G" was marketing.
#
# Measured, not assumed (2026-08-31): every Java class in the two JARs is
# byte-identical, topaz.xml (partitions + LVM) is identical, boot-topaz.bin is
# identical, and the two rootfs tarballs carry the SAME 19085 members with 172
# files differing -- all rebuild noise (rebuilt .so's at identical sizes,
# gzip-stamped tarballs, the ipkg db). Nothing this file patches is among them.
#
# So a variant is not a fork, it is this same bake against the other JAR. What
# really differs is payload the harness passes through untouched: att.tar's
# carrier ipks, and a 30MB topazumtsfw.tar modem firmware where the Wi-Fi JAR
# ships a 0-byte placeholder.
#
# Each variant gets its own work dir and its own overlay trees so the two never
# overwrite each other's generated output. BUILDMARK stays a SINGLE monotonic
# counter across variants (a mark must identify one image); the manifest records
# which variant a mark was baked for, and build-ce-doctor.sh refuses to repack an
# overlay whose manifest names a different one.
VARIANTS = {
    "hp":  {"jar": "webosdoctorp305hstnhwifi.jar", "work": "work",
            "overlay": "full-ce",     "firstuse": "community-firstuse"},
    "att": {"jar": "webosdoctorp305hstnhatt.jar",  "work": "work-att",
            "overlay": "full-ce-att", "firstuse": "community-firstuse-att"},
}
VARIANT = os.environ.get("CE_VARIANT", "hp")
if VARIANT not in VARIANTS:
    sys.exit(f"ERROR: unknown CE_VARIANT={VARIANT!r} "
             f"(known: {', '.join(sorted(VARIANTS))})")
_V = VARIANTS[VARIANT]
WORK = os.path.join(BUILD, _V["work"])
OEM_JAR = os.environ.get("CE_OEM_JAR") or os.path.join(PROJ, _V["jar"])
ROOTFS_TGZ = os.path.join(WORK, "webos", "nova-cust-image-topaz.rootfs.tar.gz")

# The release this image is: /etc/palm-build-info PRODUCT_VERSION_STRING is
# "webOS CE <CE_VERSION>" (tier 19). 3.1.0 shipped as 600070/600071 -- tag
# 3.1.0-CE-Release.
CE_VERSION = "3.3.0"
# Each major release gets its own block of BUILDMARKs so a mark says which
# release it belongs to: 3.1.0 used 6000xx (shipped 600070/600071); 3.2.0
# starts at 600100. The counter still only goes up -- the OTA fingerprint
# keys on it -- so a release's floor only ever lifts it. (600078 was the one
# 3.2.0 bake made before this floor existed.) Minor versions jump by 100
# (user, 2026-12-13): 3.3.0 is 6002xx. Its first six bakes (600123-600128)
# were made before this floor, so 3.3.0 continues at 600206.
MARK_FLOOR = {"3.2.0": 600100, "3.3.0": 600206}
LUNACE = os.path.join(SIBLINGS, "LunaCE")

ATI = os.path.join(PROJ, "AddToImage")
POR = os.path.join(ATI, "PatchOrReplace")
NEWAPPS = os.path.join(ATI, "NewApps")
# ipks that ship as PRELOADS (staged under /usr/palm/ipkgs, installed to
# /media/cryptofs/apps at first boot) rather than baked into the rootfs.
PREINSTALL = os.path.join(ATI, "PreInstall")
MEDIA = os.path.join(ATI, "Media-Internal")


def _natkey(name):
    """Natural-sort key: digit runs compare numerically ("1.0.10" > "1.0.9")."""
    return [(0, int(t)) if t.isdigit() else (1, t)
            for t in re.split(r"(\d+)", name)]


def _verkey(path, pkgprefix):
    """Natural-sort key over the VERSION FIELD ONLY of <pkgprefix>_<ver>_<arch>.ipk.

    Sorting the whole filename gets a shorter-prefix version wrong: the tail
    after the common part is "_all.ipk" for 1.0.1 but "." for 1.0.1.1, and
    "." < "_", so plain natural sort ranked 1.0.1 ABOVE 1.0.1.1 and baked the
    superseded ipk. Comparing just "1.0.1" vs "1.0.1.1" leaves "" vs "." and
    orders correctly."""
    ver = os.path.basename(path)[len(pkgprefix) + 1:].rsplit("_", 1)[0]
    return _natkey(ver)


def ati_ipk(folder, pkgprefix):
    """Highest-versioned <pkgprefix>_*.ipk in an AddToImage folder (natural
    sort of the version field). mtime was used before, but git does not preserve
    mtimes, so a fresh clone made the pick arbitrary; a corrected rebuild that
    reuses the same version string overwrites the same filename, so version
    order loses nothing."""
    cands = glob.glob(os.path.join(folder, pkgprefix + "_*.ipk"))
    if not cands:
        sys.exit(f"ERROR: no {pkgprefix}_*.ipk in {folder}")
    return max(cands, key=lambda p: _verkey(p, pkgprefix))


# Password Show/Hide (Lunacy's Enyo patch 0018, from webOS-ports/enyo-1.0 4efd9b9),
# applied to the stock Enyo and kept as finished files in system/. The core build is
# what apps load (framework/build); source/ is its readable twin. credentials.js
# (accounts library, tier 11d) and CaptivePortalControl.js (sure_replace) get their
# one-line `revealable: true` where those files are already handled.
ENYO_FW = "usr/palm/frameworks/enyo/0.10/framework"
ENYO_REVEAL_FILES = [ENYO_FW + "/" + f for f in (
    "build/enyo-build.js", "build/enyo-build.css",
    "lib/authlib/source/SetPasswordDialog.js", "lib/wifi/wifi.js",
    "source/palm/controls/input/PasswordInput.js",
    "source/palm/themes/Onyx/css/PasswordInput.css",
    "source/palm/themes/Onyx/depends.js",
    "source/resources/de.json", "source/resources/es.json",
    "source/resources/fr.json", "source/resources/it.json")]


def inputs_stamp():
    """sha256 over (relpath, sha256) of EVERY file under AddToImage/ plus the
    LunaCE binary -- the complete input set, not just the ipks bake.py names.
    Written into the build manifest; build-ce-doctor.sh recomputes it and
    refuses to repack an overlay whose inputs have since changed (the generated
    overlay is tracked in git, so a stale one is indistinguishable from a fresh
    one by looking at it)."""
    h = hashlib.sha256()
    entries = []
    for dp, dns, fns in os.walk(ATI):
        dns.sort()
        for fn in sorted(fns):
            full = os.path.join(dp, fn)
            if os.path.islink(full):
                continue
            with open(full, "rb") as f:
                d = hashlib.sha256(f.read()).hexdigest()
            entries.append((os.path.relpath(full, PROJ), d))
    # source files outside AddToImage that bake.py splices into the image
    for rel in tuple("system/" + f for f in ENYO_REVEAL_FILES) + (
                "packages/webos-chat/imwrap-resident-wait.block",
                "build/full-ce/emoji-font/CE-Emoji.ttf",
                "build/full-ce/emoji-font/OFL.txt",
                "build/full-ce/emoji-font/webkit_fallback_patch.py",
                "packages/ce-emoji/ATTRIBUTION.txt",
                "system/usr/palm/sysmgr/images/hp-logo.png",
                "system/usr/palm/sysmgr/images/hp-logo-bright.png",
                "system/boot/boot-images/BootLogo.tga",
                "build/full-ce/hp_wording.py",
                "packages/mailshim/prebuilt/usr/lib/ssl11mail/libce-mailshim.so",
                *(f"system/usr/palm/services/{OAUTH_SERVICE}/{f}" for f in OAUTH_SERVICE_FILES),
                *("system/" + f for f in OAUTH_BUS_FILES),
                *(os.path.relpath(os.path.join(dp, fn), PROJ)
                  for root in [os.path.join(PROJ, "apps", SIGNIN_APP)] + [
                      os.path.join(PROJ, "system/usr/palm/public/accounts", t) for t in OAUTH_TEMPLATES]
                  for dp, _, fns in sorted(os.walk(root)) for fn in sorted(fns)),
                "build/full-ce/deviceinfo/about/ce-about-moon.png") + tuple(
                    os.path.relpath(os.path.join(dp, fn), PROJ)
                    for dp, _, fns in sorted(os.walk(os.path.join(PROJ, "packages", "smartkey", "prebuilt")))
                    for fn in sorted(fns)) + tuple(
                    os.path.relpath(os.path.join(dp, fn), PROJ)
                    for dp, _, fns in sorted(os.walk(os.path.join(PROJ, "packages", "es-lower", "prebuilt")))
                    for fn in sorted(fns)) + tuple(
                    os.path.relpath(os.path.join(dp, fn), PROJ)
                    for dp, _, fns in sorted(os.walk(os.path.join(PROJ, "packages", "uberkernel-audiotest", "prebuilt")))
                    for fn in sorted(fns)) + tuple(
                    "packages/ce-emoji/images/72/" + n for n in sorted(
                        os.listdir(os.path.join(PROJ, "packages", "ce-emoji", "images", "72")))):
        with open(os.path.join(PROJ, rel), "rb") as f:
            entries.append((rel, hashlib.sha256(f.read()).hexdigest()))
    lunace_bin = os.path.join(LUNACE, "bin", "LunaSysMgr-LunaCE-topaz")
    if os.path.exists(lunace_bin):
        with open(lunace_bin, "rb") as f:
            entries.append(("LunaCE/bin/LunaSysMgr-LunaCE-topaz",
                            hashlib.sha256(f.read()).hexdigest()))
    for rel, d in entries:
        h.update(f"{rel}\0{d}\n".encode())
    return h.hexdigest()


IPK = {
    "browser":     ati_ipk(POR, "org.webosinternals.browser-tls13"),
    "downloadmgr": ati_ipk(POR, "org.webosinternals.downloadmgr-tls13"),
    "luna":        ati_ipk(POR, "org.webosinternals.luna-tls13"),
    "mail":        ati_ipk(POR, "org.webosinternals.mail-tls13"),
    "kernel":      ati_ipk(POR, "org.webosinternals.kernels.uber-kernel-touchpad"),
    "catalog":     ati_ipk(PREINSTALL, "com.palm.app.enyo-findapps"),
    "maps":        ati_ipk(PREINSTALL, "com.palm.app.maps"),
    # NOTE the FILENAME has an underscore: com.palm_.rootcertsupdate_*
    "rootcerts":   ati_ipk(POR, "com.palm_.rootcertsupdate"),
    "synergy":     ati_ipk(POR, "com.palm.synergy.generic"),
    "preware":     ati_ipk(PREINSTALL, "org.webosinternals.preware"),
    "govnah":      ati_ipk(NEWAPPS, "org.webosinternals.govnah"),
    "usb":         ati_ipk(NEWAPPS, "com.webosarchive.usbsettings"),
    "bt":          ati_ipk(POR, "org.webosarchive.btgamepad"),
    # the CE video player (apps/com.palm.app.videos, packaged by
    # scripts/videos-app.sh release); Photos and the stock mimetype handler
    # hand off to it -- see Docs/VIDEO-PLAYER-REWRITE.md
    "videos":      ati_ipk(NEWAPPS, "com.palm.app.videos"),
    # GStreamer souphttpsrc replacement on the CE libcurl (HTTPS streaming);
    # build/full-ce/media-tls13, packaged by scripts/media-tls13.sh release
    "media_tls":   ati_ipk(NEWAPPS, "org.webosarchive.media-tls13"),
    # the scientific Calculator (apps/com.palm.app.calculator, packaged by
    # scripts/calculator-app.sh release). PatchOrReplace: it takes over the
    # stock preload under the same package name and app id.
    "calculator":  ati_ipk(POR, "com.palm.app.calculator"),
    # the CE Calendar (apps/com.palm.app.calendar, packaged by
    # scripts/calendar-app.sh release): an on-device calendar instead of the
    # dead HP account. Its app tree replaces the one inside the stock staged
    # preload ipk (see edit_calendar) -- the ipk itself is not installed.
    "calendar":    ati_ipk(POR, "com.palm.app.calendar"),
    # the CE Contacts 3.2.0 (apps/com.palm.app.contacts, packaged by
    # scripts/contacts-app.sh release): the community 3.0.6701 Contacts plus
    # CE's on-device first launch. Baked as a rootfs app, like the Calculator.
    "contacts":    ati_ipk(POR, "com.palm.app.contacts"),
    # the CE Photos & Videos 3.2.0 (apps/com.palm.app.photos, packaged by
    # scripts/photos-app.sh release). Like the Calendar, its app tree replaces
    # the one inside the stock staged preload ipk (see edit_photos).
    "photos":      ati_ipk(POR, "com.palm.app.photos"),
    # woce-backup: a working Backup/Restore that stores on the device.
    # PatchOrReplace, not NewApps -- it takes over the stock
    # com.palm.app.backup id (the stock app is a dead UI over Palm's
    # retired cloud service).
    "backup":      ati_ipk(POR, "com.palm.app.backup"),
}

# The community core-apps suite: *-overwrite ipks (shared pmPostInstall.script
# family) that replace a stock app/service/framework wholesale (payload.tar.gz
# into the dir named by dest.txt) or surgically (files.txt + files.tar.gz).
# Replayed by bake_overwrite_ipk(); order is not load-bearing.
OVERWRITE_IPKS = {
    "acct-app":     ati_ipk(POR, "com.palm.app.accounts"),
    "messaging":    ati_ipk(POR, "com.palm.app.messaging"),
    "phone":        ati_ipk(POR, "com.palm.app.phone"),
    "chatthreader": ati_ipk(POR, "com.palm.messaging.chatthreader"),
    "svc-accounts": ati_ipk(POR, "com.palm.service.accounts"),
    "linker":       ati_ipk(POR, "com.palm.service.contacts.linker"),
    "cpm":          ati_ipk(POR, "contacts.plugin.messaging"),
    "enyo-acct":    ati_ipk(POR, "enyo-accounts"),
    "enyo-cui":     ati_ipk(POR, "enyo-contactsui"),
    "systemui":     ati_ipk(POR, "luna-systemui"),
    "msg-lib":      ati_ipk(POR, "messaging.library"),
}
# Consumed by the community-firstuse layer (make-overlay.sh), not by this
# script -- listed so the build manifest records them too.
FIRSTUSE_IPKS = {
    "curl":     ati_ipk(POR, "org.webosinternals.curl-tls13"),
    "ntpdate":  ati_ipk(POR, "org.webosinternals.ntpdate-sync"),
    "oobe":     ati_ipk(os.path.join(ATI, "OOBE"), "org.webosarchive.webosaccount"),
}
# org.webosarchive.tls-updates is a META package (README-only payload; its
# Depends list is what we bake individually) — deliberately not consumed.
# org.webosinternals.{curl-tls13,ntpdate-sync} are baked by the community-
# firstuse overlay (make-overlay.sh), which now also prefers AddToImage.
# org.webosinternals.mojomail-imap-tagfix*: the fix is a one-byte patch to the
# stock binary (md5 table below) — the ipk's payload is never read.

CF_OVERLAY = os.path.join(BUILD, "overlays", _V["firstuse"])
OUT = os.path.join(BUILD, "overlays", _V["overlay"])
OUT_ROOT = os.path.join(OUT, "rootfs")

CE_PACKAGE = "org.webosarchive.ce-files"

# The emoji fallback font the libWebKitLuna fifth-slot patch loads (tier 19b);
# Noto Emoji subset, tested on a TouchPad 2026-11-04 (Docs/EMOJI-FONT.md §2-§4).
CE_EMOJI_FONT_MD5 = "1d357754da12e42f1a66080337e33e53"

# mojomail-imap tag patch: stock md5 -> (offset, patched md5). Selected by device build.
IMAP_TAGFIX = {
    "9f6489ae48fc131733c1a88a9aa1056a": (991784, "78956f6daf374a9a940e914459f234c3"),
    "df8d18e4e3bbd3dbbe2a2e1fa32c9921": (991664, "d127895e6d5d1b2c009fd11ea03cfbad"),
}

MAILSSL_CNF = (
    "openssl_conf = openssl_init\n"
    "[openssl_init]\n"
    "ssl_conf = ssl_sect\n"
    "[ssl_sect]\n"
    "system_default = system_default_sect\n"
    "[system_default_sect]\n"
    "MaxProtocol = TLSv1.2\n"
    "SignatureAlgorithms = RSA+SHA256:RSA+SHA384:RSA+SHA512\n"
)
MAIL_PFX = ("/usr/bin/env LD_BIND_NOW=1 LD_LIBRARY_PATH=/usr/lib/ssl11mail "
            "LD_PRELOAD=/usr/lib/ssl11mail/libssl_compat.so "
            "CURL_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt "
            "SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt")
MAIL_OPENSSL_CONF = "OPENSSL_CONF=/usr/lib/ssl11mail/mailssl.cnf "
# CE's mail shim (packages/mailshim, Docs/EMAIL-MODERNIZATION-PLAN.md): a second
# preload beside libssl_compat.so, for the services listed: Exchange (time zones,
# back-off, the Exchange Online adapters, bearer tokens) and IMAP and SMTP (XOAUTH2).
# It does nothing to an IMAP or SMTP login whose password isn't an OAuth handle.
MAILSHIM = "/usr/lib/ssl11mail/libce-mailshim.so"
# CE's OAuth token service (system/usr/palm/services/...): its files, and its
# role and launcher on each bus.
OAUTH_SERVICE = "com.palm.service.oauth"
OAUTH_SERVICE_FILES = ("oauth-core.js", "providers.json", "service.js", "services.json",
                       "sources.json")
SIGNIN_APP = "com.palm.app.signin"
OAUTH_TEMPLATES = ("com.palm.oauth.google", "com.palm.oauth.microsoft", "com.palm.oauth.microsoft365")
OAUTH_BUS_FILES = tuple(f"usr/share/{d}/{OAUTH_SERVICE}.{ext}" for d, ext in (
    ("ls2/roles/prv", "json"), ("ls2/roles/pub", "json"),
    ("dbus-1/system-services", "service"), ("dbus-1/services", "service")))
MAILSHIM_SERVICES = ("eas", "imap", "smtp")

CERT_EXTS = (".pem", ".cer", ".der", ".crt")

# Synergy generic's skype-disable / legacy-im-disable / google-legacy-disable
# retire lists, transcribed from its postinst. On-device these are ds_move'd to
# a cryptofs backup (reversible); CE removes them from the image (recovery is
# re-Doctoring). Entries name a file OR a directory (expanded against stock).
# DELIBERATELY absent: /usr/lib/gstreamer-0.10/libpalmgstskype.so — the
# Teams/Telegram/WhatsApp connector plugins carry a hard ELF NEEDED + RPATH on
# it, and /usr/lib/purple-2/libjabber.* stays out of the legacy-IM section
# because it's retired by the google section below (type_gtalk was its last
# consumer).
SYNERGY_RETIRE = [
    # -- skype-disable (defunct Skype stack)
    "/usr/share/dbus-1/system-services/com.palm.skype.service",
    "/usr/share/dbus-1/system-services/com.palm.skypevalidator.service",
    "/etc/palm/activities/com.palm.skype",
    "/etc/palm/activities/com.palm.skypevalidator",
    "/etc/event.d/skypekit",
    "/etc/event.d/skypekit-offport",
    "/usr/share/ls2/roles/prv/com.palm.skype.json",
    "/usr/share/ls2/roles/prv/com.palm.skypevalidator.json",
    "/etc/palm/db/kinds/com.palm.skype",
    "/etc/palm/db/permissions/com.palm.skype",
    "/etc/palm/tempdb/kinds/com.palm.skype",
    "/etc/palm/tempdb/permissions/com.palm.skype",
    "/usr/palm/public/accounts/com.palm.skype",
    "/usr/palm/applications/com.palm.app.skype",
    "/usr/bin/skypem",
    "/usr/bin/skypevalidator",
    "/usr/bin/linux-armv7-skypekit-voicepcm-videortp",
    "/var/skypekit",
    # -- legacy-im-disable: AOL/AIM
    "/usr/palm/public/accounts/com.palm.aol",
    "/usr/bin/imaccountvalidator",
    "/usr/share/ls2/roles/prv/com.palm.imaccountvalidator.json",
    "/usr/share/dbus-1/system-services/com.palm.imaccountvalidator.service",
    # -- legacy-im-disable: Yahoo! IM
    "/usr/bin/imyahootransport",
    "/usr/share/ls2/roles/prv/com.palm.imyahoo.json",
    "/usr/share/dbus-1/system-services/com.palm.imyahoo.service",
    "/etc/palm/activities/com.palm.imyahoo",
    "/etc/palm/db/kinds/com.palm.imcommand.yahoo",
    "/etc/palm/db/kinds/com.palm.imloginstate.yahoo",
    "/etc/palm/db/kinds/com.palm.immessage.yahoo",
    "/etc/palm/db/kinds/com.palm.contact.imyahoo",
    "/etc/palm/tempdb/kinds/com.palm.imbuddystatus.yahoo",
    # -- legacy-im-disable: Yahoo! contacts sync
    "/usr/palm/services/com.palm.service.contacts.yahoo",
    "/usr/share/ls2/roles/prv/com.palm.service.contacts.yahoo.json",
    "/usr/share/ls2/roles/pub/com.palm.service.contacts.yahoo.json",
    "/usr/share/dbus-1/system-services/com.palm.service.contacts.yahoo.service",
    "/etc/palm/db/kinds/com.palm.contact.yahoo",
    "/etc/palm/db/kinds/com.palm.contact.transport.yahoo",
    "/etc/palm/db/kinds/com.palm.account.contacts.yahoo",
    "/etc/palm/db/permissions/com.palm.contact.yahoo",
    "/etc/palm/db/permissions/com.palm.contact.transport.yahoo",
    "/etc/palm/db/permissions/com.palm.account.contacts.yahoo",
    # -- legacy-im-disable: Yahoo! calendar sync
    "/usr/palm/services/com.palm.service.calendar.yahoo",
    "/usr/share/ls2/roles/prv/com.palm.service.calendar.yahoo.json",
    "/usr/share/ls2/roles/pub/com.palm.service.calendar.yahoo.json",
    "/usr/share/dbus-1/system-services/com.palm.service.calendar.yahoo.service",
    "/etc/palm/db/kinds/com.palm.calendar.yahoo",
    "/etc/palm/db/kinds/com.palm.calendarevent.yahoo",
    "/etc/palm/db/kinds/com.palm.calendar.transport.yahoo",
    "/etc/palm/db/kinds/com.palm.calendarevent.transport.yahoo",
    "/etc/palm/db/kinds/com.palm.account.calendar.yahoo",
    "/etc/palm/db/permissions/com.palm.calendar.yahoo",
    "/etc/palm/db/permissions/com.palm.calendarevent.yahoo",
    # -- legacy-im-disable: Yahoo! master/auth service + account template
    "/usr/bin/yahoo-service",
    "/usr/share/ls2/roles/prv/com.palm.yahoo.json",
    "/usr/share/dbus-1/system-services/com.palm.yahoo.service",
    "/etc/palm/db/kinds/com.palm.yahoo.authservice",
    "/usr/palm/public/accounts/com.palm.yahoo",
    # -- legacy-im-disable: orphaned oscar/AIM/ICQ plugins + redundant SSL backends
    "/usr/lib/purple-2/libaim.so",
    "/usr/lib/purple-2/libicq.so",
    "/usr/lib/purple-2/liboscar.so",
    "/usr/lib/purple-2/liboscar.so.0",
    "/usr/lib/purple-2/liboscar.so.0.0.0",
    "/usr/lib/purple-2/ssl-gnutls.so",
    "/usr/lib/purple-2/ssl-nss.so",
    # -- google-legacy-disable: contacts sync
    "/usr/palm/services/com.palm.service.contacts.google",
    "/usr/share/ls2/roles/prv/com.palm.service.contacts.google.json",
    "/usr/share/ls2/roles/pub/com.palm.service.contacts.google.json",
    "/usr/share/dbus-1/system-services/com.palm.service.contacts.google.service",
    "/etc/palm/db/kinds/com.palm.contact.google",
    "/etc/palm/db/kinds/com.palm.contact.transport.google",
    "/etc/palm/db/kinds/com.palm.account.contacts.google",
    "/etc/palm/db/permissions/com.palm.contact.google",
    "/etc/palm/db/permissions/com.palm.contact.transport.google",
    "/etc/palm/db/permissions/com.palm.account.contacts.google",
    # -- google-legacy-disable: calendar sync
    "/usr/palm/services/com.palm.service.calendar.google",
    "/usr/share/ls2/roles/prv/com.palm.service.calendar.google.json",
    "/usr/share/ls2/roles/pub/com.palm.service.calendar.google.json",
    "/usr/share/dbus-1/system-services/com.palm.service.calendar.google.service",
    "/etc/palm/db/kinds/com.palm.calendar.google",
    "/etc/palm/db/kinds/com.palm.calendarevent.google",
    "/etc/palm/db/kinds/com.palm.calendar.transport.google",
    "/etc/palm/db/kinds/com.palm.calendarevent.transport.google",
    "/etc/palm/db/kinds/com.palm.account.calendar.google",
    "/etc/palm/db/permissions/com.palm.calendar.google",
    "/etc/palm/db/permissions/com.palm.calendarevent.google",
    # -- google-legacy-disable: account template + orphaned jabber/xmpp plugins
    "/usr/palm/public/accounts/com.palm.google",
    "/usr/lib/purple-2/libjabber.so",
    "/usr/lib/purple-2/libjabber.so.0",
    "/usr/lib/purple-2/libjabber.so.0.0.0",
    "/usr/lib/purple-2/libxmpp.so",
]


def log(m): print(f"[bake] {m}")


def md5(b):
    return hashlib.md5(b).hexdigest()


# ---- helpers ----------------------------------------------------------------

def ipk_extract_data(ipk_path, dest):
    """ar x <ipk>; tar xzf data.tar.gz -> dest. Returns dest."""
    os.makedirs(dest, exist_ok=True)
    tmp = os.path.join(dest, "_ar")
    os.makedirs(tmp, exist_ok=True)
    subprocess.run(["ar", "x", ipk_path], cwd=tmp, check=True)
    with tarfile.open(os.path.join(tmp, "data.tar.gz")) as tf:
        tf.extractall(dest, filter="data")
    return dest


# The Settings tab, alphabetical by English title. Every app that lands on it
# is listed, including the ones the stock layout never named (Govnah, USB
# Settings), which the launcher would otherwise append unsorted at the end.
SETTINGS_TITLES = {
    "com.palm.app.accounts": "Accounts",
    "com.palm.app.backup": "Backup",
    "com.palm.app.bluetooth": "Bluetooth",
    "com.palm.app.dateandtime": "Date & Time",
    "com.palm.app.deviceinfo": "Device Info",
    "com.palm.app.exhibitionpreferences": "Exhibition",
    "org.webosinternals.govnah": "Govnah",
    "com.palm.app.help": "Help",
    "com.palm.app.searchpreferences": "Just Type",
    "com.palm.app.location": "Location Services",
    "com.palm.app.printmanager": "Print Manager",
    "com.palm.app.languagepicker": "Regional Settings",
    "com.palm.app.screenlock": "Screen & Lock",
    "com.palm.app.swmanager": "Software Manager",
    "com.palm.app.soundsandalerts": "Sounds & Ringtones",
    "com.palm.app.updates": "System Updates",
    "com.palm.app.textassist": "Text Assist",
    "com.webosarchive.usbsettings": "USB Settings",
    "com.palm.app.vpn": "VPN",
    "com.palm.app.wifi": "Wi-Fi",
}


def bake_launcher_layout(tmp, stock_dock):
    """The launcher's first-boot page layout, from the variant's own
    customization payload (hp.tar / att.tar), rewritten for CE: Video Player
    on the Apps tab after Music, the Settings tab alphabetical.

    The launcher reads /usr/lib/luna/customization/default-launcher-page-
    layout.json, which the Doctor installs from that payload AFTER the rootfs,
    so the image cannot replace it. The result goes to the rootfs
    (/etc/palm/default-launcher-page-layout.json) and ce-firstboot-tweaks
    copies it over the customization one on every boot, early, before first use
    ends and the launcher is first built. (600101-600116 relied on
    IgnoreLegacyCustomizationFiles and the /etc/palm fallback instead, which
    LunaCE never loads: see the operational settings above.) The dock comes
    from the payload's file, which must equal the rootfs one. Only a launcher
    with no saved layout (a fresh flash, a Full Erase) reads any of this."""
    import zipfile
    log("tier: launcher layout (Video Player after Music, Settings alphabetical)")
    with zipfile.ZipFile(OEM_JAR) as jz:
        custs = [n for n in jz.namelist() if re.fullmatch(r"resources/(?!webOS\.)[^/]+\.tar", n)]
        found = []
        for cn in custs:
            with tarfile.open(fileobj=io.BytesIO(jz.read(cn))) as ct:
                for m in ct.getmembers():
                    if re.fullmatch(r"(\./)?sweatshop-[^/]+\.ipk", m.name):
                        found.append((cn, m.name, ct.extractfile(m).read()))
    if len(found) != 1:
        sys.exit(f"ERROR: expected one sweatshop ipk in {OEM_JAR}'s customization tar, "
                 f"found {[(c, n) for c, n, _ in found]}")
    cn, ipkname, ipkdata = found[0]
    ipk = os.path.join(tmp, "custpayload.ipk")
    with open(ipk, "wb") as f:
        f.write(ipkdata)
    d = ipk_extract_data(ipk, os.path.join(tmp, "custpayload"))
    cust = os.path.join(d, "usr/lib/luna/customization")
    layout = json.load(open(os.path.join(cust, "default-launcher-page-layout.json")))
    cust_dock = json.load(open(os.path.join(cust, "default-dock-positions.json")))
    if cust_dock != json.loads(stock_dock):
        sys.exit(f"ERROR: {cn} {ipkname}: its dock positions differ from the rootfs "
                 "default; CE does not edit the dock, so this payload is unexpected")
    pages = {p.get("title"): p for p in layout}
    if not {"apps", "prefs"} <= set(pages):
        sys.exit(f"ERROR: {cn} layout has no apps/prefs page: {sorted(pages)}")

    apps = [i for i in pages["apps"]["items"] if i != "com.palm.app.videos_default"]
    if "com.palm.app.musicplayer_default" not in apps:
        sys.exit(f"ERROR: {cn} layout: no Music icon on the apps page to place Video Player after")
    apps.insert(apps.index("com.palm.app.musicplayer_default") + 1, "com.palm.app.videos_default")
    pages["apps"]["items"] = apps

    prefs = [i[:-len("_default")] for i in pages["prefs"]["items"]]
    ids = list(dict.fromkeys(prefs + list(SETTINGS_TITLES)))
    known = sorted((i for i in ids if i in SETTINGS_TITLES), key=lambda i: SETTINGS_TITLES[i].lower())
    unknown = [i for i in ids if i not in SETTINGS_TITLES]
    for i in unknown:
        log(f"  WARNING: Settings entry {i} has no title in SETTINGS_TITLES; kept at the end, unsorted")
    pages["prefs"]["items"] = [i + "_default" for i in known + unknown]

    w("etc/palm/default-launcher-page-layout.json", json.dumps(layout, indent=1) + "\n", 0o644)
    log(f"  from {cn}/{ipkname}: Video Player after Music; Settings: "
        + ", ".join(SETTINGS_TITLES[i] for i in known))


def read_rootfs(tgz, exact=(), prefixes=()):
    """Single streaming pass. Returns {member_name: entry} where entry is
    {'type':'file','data':bytes} or {'type':'link','link':target}."""
    out = {}
    exact = set(exact)
    prefixes = tuple(prefixes)
    with tarfile.open(tgz, mode="r|gz") as tf:
        for m in tf:
            if m.name not in exact and not m.name.startswith(prefixes):
                continue
            if m.isfile():
                out[m.name] = {"type": "file", "data": tf.extractfile(m).read()}
            elif m.issym():
                out[m.name] = {"type": "link", "link": m.linkname}
    missing = exact - set(out)
    if missing:
        sys.exit(f"ERROR: rootfs members not found: {sorted(missing)}")
    return out


def ipk_version(path):
    """Version component of an ipk FILENAME (<pkg>_<version>_<arch>.ipk)."""
    parts = os.path.basename(path).split("_")
    if len(parts) < 3:
        sys.exit(f"ERROR: cannot parse version from ipk filename: {path}")
    return parts[-2]


def read_rootfs_names(tgz, prefixes):
    """Streaming pass collecting the NAMES of file/symlink members under the
    given prefixes (no data — cheap even for large subtrees)."""
    prefixes = tuple(prefixes)
    names = set()
    with tarfile.open(tgz, mode="r|gz") as tf:
        for m in tf:
            if (m.isfile() or m.issym()) and m.name.startswith(prefixes):
                names.add(m.name)
    return names


# Bus names of the services CE ships inside staged preloads (cryptofs). Filled
# while the preloads are edited; ce-register-cryptofs-services registers them.
CE_CRYPTOFS_SERVICES = []

# Every file this script authors, so the verify pass at the end can check the
# ones whose failure mode is silent. Python syntax errors stop the build
# instantly; a busted line of shell inside one of these string literals ships
# and only surfaces on a flashed device.
WROTE = []


def w(relpath, data, mode=0o644):
    """Write a regular file into the overlay rootfs tree."""
    p = os.path.join(OUT_ROOT, relpath)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as f:
        f.write(data if isinstance(data, (bytes, bytearray)) else data.encode())
    os.chmod(p, mode)
    WROTE.append(relpath)
    log(f"  file    /{relpath} ({len(data)} bytes, {mode:o})")


UPSTART_BLOCK_RE = re.compile(
    r"^(?:pre-start |post-start |pre-stop |post-stop )?script$(.*?)^end script$",
    re.M | re.S)


CE_JOB_SCRIPT_DIR = "usr/palm/ce-seed/jobs"


def externalise_job_scripts():
    """Move every CE job's inline `script` body into its own file.

    upstart on this device SIGSEGVs in job_run_process while spawning a job
    with a large inline script. Captured twice on fresh flashes, 600042 and
    600049, same stack every time:

        #03 job_run_process  #04 job_change_state
        #05 job_handle_event_finished  #06 event_poll

    600049's pre-crash log names the job outright -- upstart died 21ms after
    `ce-firstboot-tweaks state changed from pre-start to spawned`, with
    ce-remove-preloads starting on the same `stopped configurator` event in the
    same tick. It is not a Luna Restart artefact; that merely coincided the
    first time.

    Size is the distinguishing feature. Stock's largest inline script is
    powerd's 2549 bytes; ours were 3149 (ce-firstboot-tweaks) and 9255
    (ce-cryptofs-seed). Old upstart feeds a script block to the shell down a
    pipe from that exact frame, so an oversized body is the obvious suspect --
    but the precise mechanism is NOT proven, so this does not tune a threshold
    it cannot justify. Every CE job body moves out, uniformly, and what upstart
    has to pipe becomes one short line.

    The aftermath is why this matters more than it looks: upstart re-execs
    after the fault and loses its job table, so `respawn` silently stops and
    the next daemon to die stays dead. A device can look fine for hours and
    then fail inexplicably.

    Semantics are preserved exactly: bodies still run under `sh -e`, and the
    job keeps its script/end script shape so nothing about its lifecycle
    changes. (`-e` only aborts on a failing command that stands alone or ends
    an AND/OR list -- `[ -f x ] && exit 0` and `[ ! -d x ] || cmd` are both
    safe, verified under dash and busybox ash. Anything that may legitimately
    fail on its own line still wants `|| true`.)
    """
    evd = os.path.join(OUT_ROOT, "etc/event.d")
    if not os.path.isdir(evd):
        return
    moved = 0
    for name in sorted(os.listdir(evd)):
        if not (name.startswith("ce-") or name.startswith("woce-")):
            continue
        jobpath = os.path.join(evd, name)
        if not os.path.isfile(jobpath):
            continue
        body = open(jobpath, encoding="utf-8").read()
        blocks = UPSTART_BLOCK_RE.findall(body)
        if len(blocks) != 1:
            continue                      # no script, or pre-start etc: leave alone
        script = blocks[0]
        if script.strip() == "":
            continue
        rel = f"{CE_JOB_SCRIPT_DIR}/{name}.sh"
        w(rel, "#!/bin/sh\n"
               f"# GENERATED by bake.py from /etc/event.d/{name} -- do not edit.\n"
               "# Lives outside the job because upstart segfaults spawning a job\n"
               "# with a large inline script (see externalise_job_scripts).\n"
               "# Run by that job as `sh -e`: a lone failing command aborts it.\n"
               + script.lstrip("\n"), 0o755)
        # Replace only the block's contents, keeping script/end script intact.
        newbody = body.replace(script, f"\n    exec sh -e /{rel}\n", 1)
        if newbody == body:
            sys.exit(f"ERROR: could not externalise the script in {name}")
        w(f"etc/event.d/{name}", newbody, 0o644)
        moved += 1
    log(f"externalised {moved} CE job script(s) to /{CE_JOB_SCRIPT_DIR} "
        "(upstart crashes spawning large inline scripts)")


def verify_generated_sources():
    """Syntax-check the code we author for the device, and fail the build if it
    is broken.

    The two languages that reach the device from here — upstart job shell and
    the account app's JavaScript — are written as string literals and patches,
    where nothing but this check stands between a typo and a flashed image. A
    Python error stops the build in the first second; a shell error inside one
    of those literals used to sail through, get flashed, and be discovered on
    a device an hour later. Cheap check, expensive failure.
    """
    sh_files, sh_blocks, js_files, problems = 0, 0, 0, []

    # The device runs busybox ash, so parse with busybox when the host has it;
    # dash/bash `sh -n` is the fallback and accepts a slightly different dialect.
    busybox = shutil.which("busybox")
    sh_cmd = [busybox, "sh", "-n"] if busybox else ["sh", "-n"]

    def sh_n(text, label):
        nonlocal sh_blocks
        sh_blocks += 1
        tmp = os.path.join(tempfile.gettempdir(), "ce-shellcheck.sh")
        with open(tmp, "w") as f:
            f.write(text)
        r = subprocess.run([*sh_cmd, tmp], capture_output=True, text=True)
        if r.returncode != 0:
            problems.append(f"{label}: {r.stderr.strip()}")

    evd = os.path.join(OUT_ROOT, "etc/event.d")
    if os.path.isdir(evd):
        for name in sorted(os.listdir(evd)):
            p = os.path.join(evd, name)
            if not os.path.isfile(p):
                continue
            body = open(p, errors="replace").read()
            blocks = UPSTART_BLOCK_RE.findall(body)
            if blocks:
                sh_files += 1
            for i, b in enumerate(blocks):
                sh_n(b, f"/etc/event.d/{name} (block {i + 1})")

    # standalone shell we generate (launch wrappers, seed + helper scripts)
    for rel in sorted(set(WROTE)):
        p = os.path.join(OUT_ROOT, rel)
        if not os.path.isfile(p):
            continue
        head = open(p, "rb").read(64)
        if head.startswith(b"#!") and (b"/sh" in head.split(b"\n")[0]
                                       or b"/bash" in head.split(b"\n")[0]):
            sh_files += 1
            sh_n(open(p, errors="replace").read(), f"/{rel}")

    # JavaScript we author or rewrite (the account app's patched files come via
    # the community-firstuse layer and are checked in make-overlay.sh too)
    node = shutil.which("node") or shutil.which("nodejs")
    js_targets = [r for r in sorted(set(WROTE)) if r.endswith(".js")]
    if js_targets and not node:
        problems.append(
            "node/nodejs not found — cannot syntax-check generated JavaScript. "
            "Install node, or set CE_SKIP_JS_CHECK=1 to build anyway (not "
            "recommended: a JS typo here is only discoverable on a flashed device)")
    elif node:
        for rel in js_targets:
            p = os.path.join(OUT_ROOT, rel)
            if not os.path.isfile(p):
                continue
            js_files += 1
            # Mojo builtins (mojo/builtins/*.js) are V8-internal code that calls
            # natives such as %FunctionSetPrototype; stock ones parse only so.
            flags = (["--allow-natives-syntax"]
                     if rel.startswith("usr/palm/frameworks/mojo/builtins/") else [])
            r = subprocess.run([node, *flags, "--check", p], capture_output=True, text=True)
            if r.returncode != 0:
                problems.append(f"/{rel}: {r.stderr.strip().splitlines()[-1] if r.stderr.strip() else 'parse error'}")

    if problems and os.environ.get("CE_SKIP_JS_CHECK") == "1":
        problems = [p for p in problems if "node/nodejs not found" not in p]
    if problems:
        sys.exit("[bake] FATAL: generated sources failed syntax check:\n  - "
                 + "\n  - ".join(problems))
    log(f"verified: {sh_blocks} shell block(s) in {sh_files} file(s) "
        f"({'busybox ash' if busybox else 'host sh'}), "
        f"{js_files} generated .js file(s) — all parse")


def wcopy(relpath, srcfile, mode=0o644):
    with open(srcfile, "rb") as f:
        w(relpath, f.read(), mode)


def symlink(relpath, target):
    """Create a real symlink in the overlay tree (harness reads it with readlink)."""
    p = os.path.join(OUT_ROOT, relpath)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    if os.path.lexists(p):
        os.remove(p)
    os.symlink(target, p)
    log(f"  symlink /{relpath} -> {target}")


def pack_cryptofs_seed(epoch):
    """/usr/palm/ce-seed/cryptofs/ -> cryptofs.tar.xz + cryptofs.list, tree removed.

    / must stay under 90% used (the user, 2026-12-13), and the seed is 59 MB of
    files that only ever get copied into cryptofs (the Synergy runtime, smartKey's
    dictionaries, ...): xz brings it to about 13 MB. ce-cryptofs-seed and
    ce-ota-finish unpack it; the list (md5, size, path per file) is what they
    verify against, and what make-payload.py finish-list reads in a later OTA.
    The device's /usr/bin/xz is xz-embedded's decoder: CRC32 checks only, and a
    1 MiB dictionary is what es-lower's seed proved. Deterministic: sorted
    names, root:root, mtime = the build epoch (busybox tar complains about 0)."""
    import tarfile, lzma, io
    rel = "usr/palm/ce-seed/cryptofs"
    root = os.path.join(OUT_ROOT, rel)
    if not os.path.isdir(root):
        sys.exit("ERROR: no cryptofs seed tree to pack")
    files = []
    for dp, dns, fns in os.walk(root):
        dns.sort()
        for fn in sorted(fns):
            full = os.path.join(dp, fn)
            arc = os.path.relpath(full, root)
            if os.path.islink(full):
                sys.exit(f"ERROR: symlink in the cryptofs seed (cryptofs holds none): {arc}")
            if " " in arc:
                sys.exit(f"ERROR: a seed path with a space, which the device jobs cannot read: {arc}")
            files.append((arc, full))
    bio = io.BytesIO()
    lines = []
    with tarfile.open(fileobj=bio, mode="w", format=tarfile.GNU_FORMAT) as t:
        for arc, full in files:
            data = open(full, "rb").read()
            ti = tarfile.TarInfo(arc)
            ti.size = len(data)
            ti.mode = 0o755 if os.stat(full).st_mode & 0o111 else 0o644
            ti.uid = ti.gid = 0
            ti.uname = ti.gname = "root"
            ti.mtime = int(epoch)
            t.addfile(ti, io.BytesIO(data))
            lines.append(f"{md5(data)} {len(data)} {arc}")
    raw = bio.getvalue()
    xz = lzma.compress(raw, format=lzma.FORMAT_XZ, check=lzma.CHECK_CRC32,
                       filters=[{"id": lzma.FILTER_LZMA2,
                                 "preset": 9 | lzma.PRESET_EXTREME, "dict_size": 1 << 20}])
    if lzma.decompress(xz) != raw:
        sys.exit("ERROR: the packed seed does not decompress to itself")
    shutil.rmtree(root)
    w(rel + ".tar.xz", xz, 0o644)
    w(rel + ".list", "\n".join(lines) + "\n", 0o644)
    log(f"  cryptofs seed: {len(files)} files, {len(raw)//1024} KB -> {len(xz)//1024} KB xz")


def bake_tree(srcroot, quiet=True, destprefix=""):
    """Bake an extracted payload tree into the overlay (at identical paths, or
    under destprefix). Skips the _ar scratch dir. Files keep exec-ness
    (755/644); symlinks kept. Returns the set of baked overlay relpaths."""
    baked = set()
    for dp, dns, fns in os.walk(srcroot):
        dns[:] = [x for x in dns if x != "_ar"]
        for fn in fns:
            full = os.path.join(dp, fn)
            rel = os.path.relpath(full, srcroot)
            if destprefix:
                rel = os.path.join(destprefix, rel)
            p = os.path.join(OUT_ROOT, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            if os.path.islink(full):
                if os.path.lexists(p):
                    os.remove(p)
                os.symlink(os.readlink(full), p)
            else:
                mode = 0o755 if (os.stat(full).st_mode & 0o111) else 0o644
                shutil.copyfile(full, p)
                os.chmod(p, mode)
            baked.add(rel)
    if quiet:
        log(f"  baked {len(baked)} entries from {os.path.basename(srcroot)}")
    return baked


def sure_replace(text, old, new, what, count=None):
    """str.replace with a loud failure if the anchor is missing (or if the
    patched form is already present — base not pristine)."""
    if new in text:
        sys.exit(f"ERROR: {what}: already patched (base not pristine)")
    c = text.count(old)
    if c == 0:
        sys.exit(f"ERROR: {what}: anchor not found: {old[:60]!r}")
    if count is not None and c != count:
        sys.exit(f"ERROR: {what}: expected {count} anchors, found {c}")
    return text.replace(old, new)


# ---- host-openssl helpers (rootcerts tier) ----------------------------------

def x509(certbytes, *args):
    inform = [] if b"CERTIFICATE" in certbytes else ["-inform", "der"]
    r = subprocess.run(["openssl", "x509", "-noout", *inform, *args],
                       input=certbytes, capture_output=True)
    return r


def cert_ok(b):
    return x509(b, "-subject").returncode == 0


def cert_not_after(b):
    """notAfter as a unix timestamp, or None if unparseable."""
    r = x509(b, "-enddate")
    if r.returncode != 0:
        return None
    txt = r.stdout.decode().strip().split("=", 1)[-1]   # "Jan  1 00:00:00 2030 GMT"
    try:
        return int(time.mktime(time.strptime(txt, "%b %d %H:%M:%S %Y %Z")) - time.timezone)
    except ValueError:
        return None


def cert_expired(b, epoch):
    """Expired AS OF `epoch` -- the build's pinned time, never the host clock,
    so the same inputs yield the same trust store on any day."""
    na = cert_not_after(b)
    return na is None or na <= epoch


def cert_hash_old(b):
    # The device's OpenSSL is 0.9.8: its `-hash` is the OLD subject-hash
    # algorithm, so links MUST be named with -subject_hash_old.
    r = x509(b, "-subject_hash_old")
    if r.returncode != 0:
        return None
    return r.stdout.decode().strip()


def cert_fingerprint(b):
    r = x509(b, "-fingerprint", "-sha1")
    if r.returncode != 0:
        return None
    return r.stdout.decode().strip().split("=", 1)[-1].replace(":", "")


# ---- main -------------------------------------------------------------------

def main():
    log(f"variant: {VARIANT} ({os.path.basename(OEM_JAR)})")
    if not os.path.exists(OEM_JAR):
        sys.exit(f"ERROR: missing OEM Doctor JAR for variant {VARIANT}: {OEM_JAR}")
    for req in (os.path.join(LUNACE, "bin", "LunaSysMgr-LunaCE-topaz"),
                *IPK.values(), *OVERWRITE_IPKS.values()):
        if not os.path.exists(req):
            sys.exit(f"ERROR: missing required input: {req}")
    # LunaSysMgr must be a clean build. An incremental one after a header change
    # shipped objects compiled against an old Settings layout in 600119, and every
    # phone app crashed LunaSysMgr (webOS-Community-Edition issue #16). LunaCE's
    # cross-build/ship.sh is the only thing that writes this record.
    lsm = os.path.join(LUNACE, "bin", "LunaSysMgr-LunaCE-topaz")
    rec = os.path.join(LUNACE, "bin", "LunaSysMgr-LunaCE.clean")
    with open(lsm, "rb") as f:
        lsm_sha = hashlib.sha256(f.read()).hexdigest()
    recorded = open(rec).read() if os.path.exists(rec) else ""
    if f"{lsm_sha}  LunaSysMgr-LunaCE-topaz" not in recorded:
        sys.exit("ERROR: LunaCE's LunaSysMgr-LunaCE-topaz is not a recorded clean build "
                 f"(sha256 {lsm_sha[:16]}…). Run LunaCE's cross-build/ship.sh.")
    log(f"input LunaSysMgr   clean build {lsm_sha[:16]}…")
    if not os.path.isdir(MEDIA):
        sys.exit(f"ERROR: missing {MEDIA}")
    for k, v in sorted(IPK.items()):
        log(f"input {k:12s} {os.path.basename(v)}")
    for k, v in sorted(OVERWRITE_IPKS.items()):
        log(f"input {k:12s} {os.path.basename(v)}")

    # Describe the tree NOW, before this run touches anything. Everything
    # below rewrites tracked files (both overlays, BUILDMARK, the manifest),
    # so a describe taken at the end always said -dirty -- every manifest
    # from 600024 to 600056 carries the flag, and it meant nothing.
    gitrev = subprocess.run(["git", "describe", "--always", "--dirty", "--tags"],
                            cwd=PROJ, capture_output=True, text=True)
    gitrev = gitrev.stdout.strip() if gitrev.returncode == 0 else "unknown"
    log(f"git: {gitrev}")
    stamp = inputs_stamp()
    log(f"inputs stamp: {stamp[:16]}...")
    # One pinned instant for everything time-dependent in this bake: BUILDTIME,
    # buildDate, and the cert-expiry cut (which used the host clock, so two
    # bakes of the same inputs months apart shipped different trust stores).
    # SOURCE_DATE_EPOCH reproduces an earlier bake exactly.
    build_epoch = int(os.environ.get("SOURCE_DATE_EPOCH") or time.time())
    # UTC, not localtime: the same epoch must give the same BUILDTIME on any host
    buildtime = time.strftime("%Y%m%d%H%M%S", time.gmtime(build_epoch))
    log(f"build epoch: {build_epoch} (BUILDTIME {buildtime})"
        + (" [SOURCE_DATE_EPOCH]" if os.environ.get("SOURCE_DATE_EPOCH") else ""))

    # 0) re-extract a PRISTINE OEM rootfs. build-ce-doctor.sh's build step copies
    # the CE rootfs over work/'s base (harness cmd_build), so a prior build leaves
    # the base already-patched; the community patches would then fail to re-apply.
    log("re-extracting pristine OEM rootfs")
    jar = OEM_JAR
    subprocess.run([sys.executable, os.path.join(BUILD, "harness.py"),
                    "extract", "--jar", jar, "--work", WORK],
                   check=True, stdout=subprocess.DEVNULL)
    if not os.path.exists(ROOTFS_TGZ):
        sys.exit(f"ERROR: extract produced no rootfs at {ROOTFS_TGZ}")

    # 1) base = the community first-use overlay (regenerate from pristine rootfs)
    log("regenerating community-firstuse overlay (base layer)")
    subprocess.run([os.path.join(BUILD, "community-firstuse", "make-overlay.sh")],
                   check=True, stdout=subprocess.DEVNULL,
                   env=dict(os.environ, CE_ROOTFS_TGZ=ROOTFS_TGZ,
                            CE_CF_OVERLAY=CF_OVERLAY))
    if os.path.exists(OUT):
        shutil.rmtree(OUT)
    shutil.copytree(CF_OVERLAY, OUT, symlinks=True)
    log("copied community-firstuse -> full-ce")

    tmp = os.path.join(HERE, ".work")
    if os.path.exists(tmp):
        shutil.rmtree(tmp)
    os.makedirs(tmp)

    # stock files needed for the replays — ONE streaming pass over the tarball
    TRUSTED_PFX = "./etc/ssl/certs/trustedcerts/"
    # LunaSysMgr's own string tables — the launcher page names live here
    SYSMGR_L10N_PFX = "./usr/palm/sysmgr/localization/"
    # universal-search provider lists, one per locale
    USEARCH_PFX = "./usr/palm/universalsearchmgr/resources/"
    HELP_SRC = "./usr/palm/applications/com.palm.app.help/help/source/"
    # Device Info: the Build row (BUILDMARK) and the CE About scene
    DEVINFO = "./usr/palm/applications/com.palm.app.deviceinfo/"
    BT_MODEL = "./usr/palm/applications/com.palm.app.bluetoothtab/app/models/Bluetooth.js"
    BT_ASSIST = ("./usr/palm/applications/com.palm.app.bluetoothtab/app/controllers/"
                 "bluetooth-assistant.js")
    stock = read_rootfs(ROOTFS_TGZ, exact=[
        "./usr/bin/media-pipeline",
        "./usr/bin/mediaserver",
        "./usr/lib/libWebKitLuna.so",
        "./usr/sbin/setcpushares-pdk",
        "./usr/sbin/setcpushares-task",
        "./usr/bin/mojomail-imap",
        "./etc/event.d/LunaSysMgr",
        "./etc/jail_pdk.conf",
        "./etc/palm-build-info",
        HELP_SRC + "UrlManager.js",
        HELP_SRC + "HelpApp.js",
        DEVINFO + "app/controllers/list-assistant.js",
        DEVINFO + "sources.json",
        DEVINFO + "index.html",
        BT_MODEL,
        BT_ASSIST,
        "./usr/share/ls2/roles/prv/com.palm.mediad.pipeline.json",
        "./usr/share/ls2/roles/pub/com.palm.mediad.pipeline.json",
        "./usr/share/dbus-1/system-services/com.palm.eas.service",
        "./usr/share/dbus-1/system-services/com.palm.imap.service",
        "./usr/share/dbus-1/system-services/com.palm.pop.service",
        "./usr/share/dbus-1/system-services/com.palm.smtp.service",
        # synergy device-setup replay targets
        "./usr/bin/PmBtEngine",
        "./usr/palm/frameworks/mediastream/submission/24mediastream.js",
        "./usr/palm/frameworks/mediastream/submission/24/concatenated.js",
        "./usr/palm/frameworks/mediastream/submission/24/javascript/StreamingPlayEngine.js",
        "./usr/palm/services/com.palm.service.photos/photos-src/base/Utils.js",
        "./usr/palm/services/com.palm.service.photos/photos-src/base/Sync-Manager.js",
        # stock staged ipks repacked with the synergy QuickOffice/Photos patches
        "./usr/palm/ipkgs/com.quickoffice.webos_2.1.2113_ARM_release-arm.ipk",
        "./usr/palm/ipkgs/com.quickoffice.ar_10.3.484_ARM_release-arm.ipk",
        "./usr/palm/ipkgs/com.palm.app.photos/com.palm.app.photos_3.0.8001_all.ipk",
        # ... and the Clock ipk, repacked only to carry a 3.1 app version
        "./usr/palm/ipkgs/com.palm.app.clock/com.palm.app.clock_3.0.1904_all.ipk",
        # ... and the Calendar ipk, repacked with the CE Calendar's app tree
        "./usr/palm/ipkgs/com.palm.app.calendar/com.palm.app.calendar_3.0.11007_all.ipk",
        # repacked by the HP-wording tier (19z)
        "./usr/palm/ipkgs/com.palm.app.email/com.palm.app.email_3.0.13600_all.ipk",
        "./usr/palm/ipkgs/com.palm.app.musicplayer/com.palm.app.musicplayer_3.0.8000_all.ipk",
        # CE platform tweaks (connectivity check, app installer, keyboard size)
        # + the JS-service launcher and the account service's dbus launcher
        "./usr/bin/run-js-service",
        "./usr/share/dbus-1/system-services/com.palm.accountservices.service",
        "./usr/bin/PmNetConfigManager",
        "./usr/palm/frameworks/enyo/0.10/framework/lib/captiveportal/CaptivePortalControl.js",
        "./usr/palm/command-resource-handlers.json",
        # PmWanDaemon: respawn-thrashes on Wi-Fi hardware (see its tier)
        "./etc/event.d/PmWanDaemon",
        # woce-backup: db8's admin caller list, and the luna-send binary
        # its privileged helper ships a second copy of (see the backup tier)
        "./etc/palm/mojodb.conf",
        "./usr/bin/luna-send",
        "./etc/palm/defaultPreferences.txt",
        "./usr/palm/default-dock-positions.json",
        # the preload registry, rewritten by the App Catalog / Maps tiers
        "./usr/palm/ipkgs/manifest.json",
        # the browser's own search fallback (see the search-engine tier)
        "./usr/palm/applications/com.palm.app.browser/source/URLSearch.js",
        # BrowserServer's job: es-lower's shim joins its LD_PRELOAD
        "./etc/event.d/browserserver",
        # the browser's Preferences: es-lower's "Modern Polyfills" toggle
        "./usr/palm/applications/com.palm.app.browser/source/Preferences.js",
        "./usr/palm/applications/com.palm.app.browser/source/BrowserApp.js",
    ], prefixes=[TRUSTED_PFX, SYSMGR_L10N_PFX, USEARCH_PFX])

    def sdata(name):
        return stock[name]["data"]

    # stock member NAMES under everything the overwrite replays diff against:
    # the replaced app/service/framework trees (to compute removals of stock
    # files the new build no longer ships), the staged-ipk store (to remove the
    # stock ipks of apps we bake — they'd install an OLD copy into cryptofs at
    # first boot, and cryptofs shadows the rootfs), and /etc/palm/db (to
    # replace stock db8 kind/permission files wherever they actually live —
    # some sit in per-owner SUBDIRS, e.g. kinds/com.palm.app.phone/).
    log("scanning stock member names for the overwrite replays")
    stock_names = read_rootfs_names(ROOTFS_TGZ, [
        "./usr/lib/luna/system/luna-systemui/data/",
        "./usr/palm/frameworks/calendar/",
        "./usr/palm/applications/com.palm.app.accounts/",
        "./usr/palm/applications/com.palm.app.phone/",
        "./usr/palm/applications/com.palm.app.enyo-findapps/",
        "./usr/palm/applications/com.palm.app.backup/",
        "./usr/palm/applications/com.palm.app.contacts/",
        # CE's system/ account templates must cover exactly the stock files
        "./usr/palm/public/accounts/com.palm.palmprofile/",
        "./usr/palm/public/accounts/com.palm.facebook/",
        "./usr/palm/public/accounts/com.palm.linkedin/",
        "./usr/palm/services/com.palm.messaging.chatthreader/",
        "./usr/palm/services/com.palm.service.accounts/",
        "./usr/palm/services/com.palm.service.contacts.linker/",
        "./usr/palm/frameworks/contacts.plugin.messaging/",
        "./usr/palm/frameworks/messaging.library/",
        "./usr/palm/frameworks/enyo/0.10/framework/lib/accounts/",
        "./usr/palm/frameworks/enyo/0.10/framework/lib/contactsui/",
        "./usr/palm/ipkgs/",
        "./usr/lib/gstreamer-0.10/",
        "./etc/palm/db/",
        "./etc/palm/tempdb/",
        # synergy retire-list entries (each is a file or a whole directory;
        # expanded precisely — exact member or members under <entry>/ — below)
        *("./" + e.lstrip("/") for e in SYNERGY_RETIRE),
    ])

    removes = []

    def remove_staged_ipk(appid):
        """Remove the stock staged-ipk subdir (ipk + icon + manifest) for an
        app this image bakes into the rootfs. app-install would otherwise
        install the OLD stock version into cryptofs at first boot, shadowing
        the baked app."""
        members = sorted(n for n in stock_names
                         if n.startswith(f"./usr/palm/ipkgs/{appid}/"))
        if not members:
            log(f"  note: no stock staged ipk for {appid} (nothing to remove)")
        for n in members:
            removes.append(n[1:])
            log(f"  remove staged {n[1:]}")

    # 2) browser-tls13 : /usr/lib/ssl11 stack + RPATH'd BrowserServer
    log("tier: browser-tls13")
    d = ipk_extract_data(IPK["browser"], os.path.join(tmp, "browser"))
    bf = os.path.join(d, "usr/palm/applications/org.webosinternals.browser-tls13/files")
    for lib in ("libssl.so.1.1", "libcrypto.so.1.1", "libssl_compat.so", "libcurl.so.4.8.0"):
        wcopy(f"usr/lib/ssl11/{lib}", os.path.join(bf, "ssl11", lib), 0o755)
    symlink("usr/lib/ssl11/libcurl.so.4", "libcurl.so.4.8.0")
    symlink("usr/lib/ssl11/libssl.so.0.9.8", "libssl.so.1.1")
    symlink("usr/lib/ssl11/libcrypto.so.0.9.8", "libcrypto.so.1.1")
    wcopy("usr/bin/BrowserServer", os.path.join(bf, "BrowserServer.rpath"), 0o755)

    # 3) downloadmgr-tls13 : /usr/lib/ssl11dl libcurl + RPATH'd LunaDownloadMgr
    log("tier: downloadmgr-tls13")
    d = ipk_extract_data(IPK["downloadmgr"], os.path.join(tmp, "dl"))
    df = os.path.join(d, "usr/palm/applications/org.webosinternals.downloadmgr-tls13/files")
    wcopy("usr/lib/ssl11dl/libcurl.so.4.5.0", os.path.join(df, "ssl11dl", "libcurl.so.4.5.0"), 0o755)
    symlink("usr/lib/ssl11dl/libcurl.so.4", "libcurl.so.4.5.0")
    wcopy("usr/bin/LunaDownloadMgr", os.path.join(df, "LunaDownloadMgr.rpath"), 0o750)

    # 4) luna-tls13 : upstart env, media-pipeline + setcpushares wrappers, LS2 roles
    log("tier: luna-tls13")
    d = ipk_extract_data(IPK["luna"], os.path.join(tmp, "luna"))
    lf = os.path.join(d, "usr/palm/applications/org.webosinternals.luna-tls13/files")
    # 4a. LunaSysMgr upstart: append ssl11 to LD_PRELOAD, add LD_LIBRARY_PATH + LD_BIND_NOW
    up = sdata("./etc/event.d/LunaSysMgr").decode()
    if "ssl11/libssl_compat.so" in up:
        sys.exit("ERROR: base LunaSysMgr upstart already ssl11-patched (base not pristine)")
    lines, done = [], False
    for ln in up.splitlines(keepends=True):
        if not done and re.search(r'export LD_PRELOAD="', ln):
            nl = ln[:-1] if ln.endswith("\n") else ln
            nl = re.sub(r'"[ \t]*$', ' /usr/lib/ssl11/libssl_compat.so"', nl)
            lines.append(nl + "\n")
            lines.append("\texport LD_LIBRARY_PATH=/usr/lib/ssl11\n")
            lines.append("\texport LD_BIND_NOW=1\n")
            done = True
        else:
            lines.append(ln)
    if not done:
        sys.exit("ERROR: LD_PRELOAD anchor not found in stock LunaSysMgr upstart")
    w("etc/event.d/LunaSysMgr", "".join(lines), 0o644)
    # 4b. media-pipeline env-scrub wrapper (+ .real target + derived LS2 roles)
    wcopy("usr/bin/media-pipeline", os.path.join(lf, "media-pipeline.wrap"), 0o755)
    w("usr/bin/media-pipeline.real", sdata("./usr/bin/media-pipeline"), 0o755)
    for scope in ("prv", "pub"):
        role = sdata(f"./usr/share/ls2/roles/{scope}/com.palm.mediad.pipeline.json").decode()
        real = role.replace("/usr/bin/media-pipeline", "/usr/bin/media-pipeline.real")
        w(f"usr/share/ls2/roles/{scope}/com.palm.mediad.pipeline.real.json", real, 0o644)
    # 4c. setcpushares-{pdk,task} env-scrub wrappers (+ .real targets)
    for name, wrapf in (("setcpushares-pdk", "setcpushares-pdk.wrap"),
                        ("setcpushares-task", "setcpushares-task.wrap")):
        wcopy(f"usr/sbin/{name}", os.path.join(lf, wrapf), 0o755)
        w(f"usr/sbin/{name}.real", sdata(f"./usr/sbin/{name}"), 0o755)

    # 5) mail-tls13 : /usr/lib/ssl11mail + mojomail launcher env + ECDSA config
    log("tier: mail-tls13")
    d = ipk_extract_data(IPK["mail"], os.path.join(tmp, "mail"))
    mf = os.path.join(d, "usr/palm/applications/org.webosinternals.mail-tls13/files/ssl11mail")
    wcopy("usr/lib/ssl11mail/libcurl.so.4.5.0", os.path.join(mf, "libcurl.so.4.5.0"), 0o755)
    symlink("usr/lib/ssl11mail/libcurl.so.4", "libcurl.so.4.5.0")
    symlink("usr/lib/ssl11mail/libssl.so.1.1", "/usr/lib/ssl11/libssl.so.1.1")
    symlink("usr/lib/ssl11mail/libcrypto.so.1.1", "/usr/lib/ssl11/libcrypto.so.1.1")
    symlink("usr/lib/ssl11mail/libssl.so.0.9.8", "/usr/lib/ssl11/libssl.so.1.1")
    symlink("usr/lib/ssl11mail/libcrypto.so.0.9.8", "/usr/lib/ssl11/libcrypto.so.1.1")
    wcopy("usr/lib/ssl11mail/libssl_compat.so", os.path.join(mf, "libssl_compat.so"), 0o755)
    w("usr/lib/ssl11mail/mailssl.cnf", MAILSSL_CNF, 0o644)
    wcopy(MAILSHIM[1:], os.path.join(PROJ, "packages", "mailshim", "prebuilt", MAILSHIM[1:]), 0o755)
    # patch the four mojomail dbus launchers
    for svc in ("eas", "imap", "pop", "smtp"):
        key = f"./usr/share/dbus-1/system-services/com.palm.{svc}.service"
        txt = sdata(key).decode()
        out = []
        for ln in txt.splitlines(keepends=True):
            if re.match(r'^Exec=/usr/bin/mojomail-', ln) and "ssl11mail" not in ln:
                ln = "Exec=" + MAIL_PFX + " " + ln[len("Exec="):]
                if svc in ("imap", "pop", "smtp"):   # ECDSA/Gmail: TLS1.2+RSA config
                    ln = ln.replace("LD_BIND_NOW=1 ", "LD_BIND_NOW=1 " + MAIL_OPENSSL_CONF, 1)
                if svc in MAILSHIM_SERVICES:         # the loader takes a colon-separated list
                    ln = ln.replace("libssl_compat.so ", "libssl_compat.so:" + MAILSHIM + " ", 1)
            out.append(ln)
        w(f"usr/share/dbus-1/system-services/com.palm.{svc}.service", "".join(out), 0o644)

    # 6) mojomail-imap-tagfix : one-byte IMAP-tag patch
    log("tier: mojomail-imap-tagfix")
    imap = bytearray(sdata("./usr/bin/mojomail-imap"))
    im_md5 = md5(bytes(imap))
    if im_md5 not in IMAP_TAGFIX:
        sys.exit(f"ERROR: mojomail-imap md5 {im_md5} not a known tagfix variant")
    off, want_md5 = IMAP_TAGFIX[im_md5]
    imap[off] = ord("A")
    if md5(bytes(imap)) != want_md5:
        sys.exit(f"ERROR: mojomail-imap patch produced {md5(bytes(imap))}, expected {want_md5}")
    w("usr/bin/mojomail-imap", bytes(imap), 0o755)
    log(f"  imap tag patched at offset {off} (md5 {im_md5[:8]} -> {want_md5[:8]})")

    # 7) LunaCE : prebuilt LunaSysMgr binary + launcher3 tab images
    log("tier: LunaCE")
    wcopy("usr/bin/LunaSysMgr", os.path.join(LUNACE, "bin", "LunaSysMgr-LunaCE-topaz"), 0o755)
    for img in ("tab-add-icon.png", "tab-delete-icon.png"):
        src = os.path.join(LUNACE, "images", "launcher3", img)
        if os.path.exists(src):
            wcopy(f"usr/palm/sysmgr/images/launcher3/{img}", src, 0o644)
    # The keyboard's emoji keys draw OpenMoji images from here (LunaCE
    # Src/ime/EmojiKeys.h cEmojiImageDir); CC BY-SA 4.0, attribution beside them.
    emoji_src = os.path.join(PROJ, "packages", "ce-emoji")
    for name in sorted(os.listdir(os.path.join(emoji_src, "images", "72"))):
        if name.endswith(".png"):
            wcopy(f"usr/palm/frameworks/ce-emoji/images/72/{name}",
                  os.path.join(emoji_src, "images", "72", name), 0o644)
    wcopy("usr/palm/frameworks/ce-emoji/ATTRIBUTION.txt",
          os.path.join(emoji_src, "ATTRIBUTION.txt"), 0o644)
    # 7b) SmartKey: CE's auto-correct (packages/smartkey) replaces the stock XT9
    # SmartKeyService -- same binary name, bus id and API, plus its dictionaries.
    log("tier: SmartKey (CE auto-correct engine)")
    sk_root = os.path.join(PROJ, "packages", "smartkey", "prebuilt")
    for dp, dns, fns in os.walk(sk_root):
        dns.sort()
        for fn in sorted(fns):
            full = os.path.join(dp, fn)
            rel = os.path.relpath(full, sk_root)
            if rel == "README.md":
                continue
            # The dictionaries (26 MB) live in cryptofs, not on / (which must stay
            # under 90% used): they ride in the compressed CE seed, and / keeps a
            # symlink per file at the path the service reads. Per file, not per
            # directory: an OTA payload cannot turn a directory into a symlink,
            # and stock owns /usr/palm/smartkey/hunspell (basicGrammar.aff, which
            # stays). Until the seed lands (after first use) the service finds no
            # dictionary and corrects nothing; the seed job restarts it.
            d_, f_ = os.path.split(rel)
            if d_ in ("usr/palm/smartkey/skd", "usr/palm/smartkey/hunspell") \
                    and f_ != "basicGrammar.aff":
                sub = d_.rsplit("/", 1)[1]
                wcopy(f"usr/palm/ce-seed/cryptofs/smartkey/{sub}/{f_}", full, 0o644)
                symlink(rel, f"/media/cryptofs/smartkey/{sub}/{f_}")
                continue
            wcopy(rel, full, 0o750 if rel == "usr/bin/SmartKeyService" else 0o644)
    # 7c) es-lower: modern JavaScript and CSS for the browser (packages/es-lower).
    # The rootfs gets only the shim and an xz seed (~3.6 MB); ce-eslower-seed
    # unpacks the helpers into /media/cryptofs/eslower every boot unless current.
    log("tier: es-lower (browser JavaScript/CSS lowering)")
    esl_root = os.path.join(PROJ, "packages", "es-lower", "prebuilt")
    for dp, dns, fns in os.walk(esl_root):
        dns.sort()
        for fn in sorted(fns):
            full = os.path.join(dp, fn)
            rel = os.path.relpath(full, esl_root)
            if rel == "README.md":
                continue
            wcopy(rel, full, 0o755 if rel in ("usr/lib/eslshim.so", "usr/palm/eslower/seed.sh") else 0o644)
    bs = sdata("./etc/event.d/browserserver").decode()
    bs = sure_replace(bs, 'export LD_PRELOAD="/usr/lib/libptmalloc3.so"',
                      'export LD_PRELOAD="/usr/lib/libptmalloc3.so /usr/lib/eslshim.so"',
                      "browserserver LD_PRELOAD", count=1)
    w("etc/event.d/browserserver", bs, 0o644)
    # Preferences > Content: "Modern Polyfills", right below Enable JavaScript. A
    # system preference (ceModernPolyfills, kept by systemservice); the shim reads
    # it from systemprefs.db and passes pages through when it is false. Absent =
    # on, so the toggle starts on.
    BPREF = "usr/palm/applications/com.palm.app.browser/source/Preferences.js"
    js = sdata("./" + BPREF).decode("utf-8")
    js = sure_replace(js,
        '\t\t\t\t\t\t{kind: "ToggleButton", name: "enableJavascript", onChange: "togglePreferenceClick", preference: "enableJavascript", type: "Browser"}\n'
        '\t\t\t\t\t]},\n',
        '\t\t\t\t\t\t{kind: "ToggleButton", name: "enableJavascript", onChange: "togglePreferenceClick", preference: "enableJavascript", type: "Browser"}\n'
        '\t\t\t\t\t]},\n'
        '\t\t\t\t\t{kind: "LabeledContainer", caption: $L("Modern Polyfills"), components: [\n'
        '\t\t\t\t\t\t{kind: "ToggleButton", name: "ceModernPolyfills", state: true, onChange: "togglePreferenceClick", preference: "ceModernPolyfills", type: "System"}\n'
        '\t\t\t\t\t]},\n',
        "browser Preferences.js Modern Polyfills toggle", count=1)
    w(BPREF, js, 0o644)
    BAPP = "usr/palm/applications/com.palm.app.browser/source/BrowserApp.js"
    js = sdata("./" + BAPP).decode("utf-8")
    js = sure_replace(js,
        '\t\t\t"flashplugins",\n\t\t\t"click2play"\n',
        '\t\t\t"flashplugins",\n\t\t\t"click2play",\n\t\t\t"ceModernPolyfills"\n',
        "browser BrowserApp.js system preference keys", count=1)
    w(BAPP, js, 0o644)

    # No "Dismissing Cards" tutorial: LunaSysMgr shows it on the first card
    # launch unless this marker exists (CardWindowManager reads
    # Settings::firstCardLaunch at startup, and writes it once the tutorial
    # has shown). Shipping the marker = the tutorial has already been seen.
    w("var/luna/preferences/used-first-card", b"", 0o644)

    # 8) App Catalog : BAKE the community enyo-findapps over the stock rootfs
    # app, removing stock files the new build no longer ships — AND removing
    # the stock staged catalog ipk.
    #
    # That staged ipk sits at a FLAT path
    # (/usr/palm/ipkgs/com.palm.app.enyo-findapps_5.0.2900_all.ipk, 14.9MB,
    # plus findapps-icon.png), not in a per-app subdir like maps, which is why
    # remove_staged_ipk() cannot match it. A previous session concluded from
    # that mismatch that "there is no staged findapps ipk" and deleted the
    # removal. The ipk is right there in the stock tarball, and app-install
    # duly installed it to cryptofs on first boot, where it SHADOWED the baked
    # build: confirmed live on 600020 — rootfs 6.1.2901, cryptofs 5.0.2900,
    # installed 15:14:47, i.e. after ce-firstboot-tweaks' deshadow pass had
    # already reported "verified clean". Every App Catalog test on 600014-600020
    # was therefore exercising the OLD stock catalog.
    # AS OF 600025 THIS TIER NO LONGER BAKES. The catalog ships as a PRELOAD ipk
    # (below); the shadowing hazard the comment above describes is gone with it,
    # because there is no rootfs copy left for a cryptofs copy to shadow. The
    # stock 5.0.2900 ipk is still removed so exactly one catalog ipk is staged.
    log(f"tier: App Catalog PRELOAD ({os.path.basename(IPK['catalog'])})")
    cat_ipk_name = os.path.basename(IPK["catalog"])
    w(f"usr/palm/ipkgs/{cat_ipk_name}", open(IPK["catalog"], "rb").read(), 0o644)
    log(f"  staged usr/palm/ipkgs/{cat_ipk_name}")
    # findapps-icon.png is the preload icon the manifest entry points at. Stock's
    # is the HP bag; take the shipped catalog's own icon, like Maps below.
    d = ipk_extract_data(IPK["catalog"], os.path.join(tmp, "catalog"))
    cat_icon_src = os.path.join(d, "usr/palm/applications/com.palm.app.enyo-findapps/icon.png")
    if not os.path.isfile(cat_icon_src):
        sys.exit(f"ERROR: {cat_ipk_name}: no icon.png in payload to stage as the preload icon")
    w("usr/palm/ipkgs/findapps-icon.png", open(cat_icon_src, "rb").read(), 0o644)
    # Remove stock's staged catalog ipk.
    cat_staged = sorted(n for n in stock_names
                        if n.startswith("./usr/palm/ipkgs/")
                        and "enyo-findapps" in n)
    if not cat_staged:
        sys.exit("ERROR: no staged App Catalog ipk found under /usr/palm/ipkgs. "
                 "Stock ships com.palm.app.enyo-findapps_*.ipk there; if this "
                 "Doctor genuinely lacks it, drop this check deliberately — do "
                 "NOT assume it is absent (that assumption shipped a shadowed "
                 "catalog in 600014-600020).")
    for n in cat_staged:
        if os.path.basename(n) == cat_ipk_name:
            continue                      # ours — never remove what we just staged
        removes.append(n[1:])
        log(f"  remove stock staged {n[1:]}")

    # 9) Maps : PRELOAD, same reasoning as the catalog. Stock stages 3.0.1 in a
    # per-app SUBDIR (ipk + icon + manifest); that subdir is removed wholesale
    # and replaced with ours so only one Maps ipk is staged. The icon is lifted
    # out of the ipk payload rather than reusing stock's, since the artwork
    # belongs to the version being shipped.
    log(f"tier: Maps PRELOAD ({os.path.basename(IPK['maps'])})")
    remove_staged_ipk("com.palm.app.maps")
    maps_ipk_name = os.path.basename(IPK["maps"])
    MAPS_STAGE = "usr/palm/ipkgs/com.palm.app.maps"
    w(f"{MAPS_STAGE}/{maps_ipk_name}", open(IPK["maps"], "rb").read(), 0o644)
    d = ipk_extract_data(IPK["maps"], os.path.join(tmp, "maps"))
    maps_icon_src = os.path.join(d, "usr/palm/applications/com.palm.app.maps/icon.png")
    if not os.path.isfile(maps_icon_src):
        sys.exit(f"ERROR: {maps_ipk_name}: no icon.png in payload to stage as the preload icon")
    w(f"{MAPS_STAGE}/com.palm.app.maps-icon.png", open(maps_icon_src, "rb").read(), 0o644)
    maps_ver = maps_ipk_name.split("_")[1]
    w(f"{MAPS_STAGE}/manifest.json", json.dumps({
        "id": "com.palm.app.maps",
        "version": maps_ver,
        "loc_name": "Maps",
        "vendor": "HP",
        "ipkgUrl": f"file:///{MAPS_STAGE}/{maps_ipk_name}",
        "iconUrl": f"file:///{MAPS_STAGE}/com.palm.app.maps-icon.png",
    }, indent=1).encode("utf-8"), 0o644)
    log(f"  staged {MAPS_STAGE}/{maps_ipk_name} (+icon, +manifest)")

    # 9b) /usr/palm/ipkgs/manifest.json — point the catalog and Maps entries at
    # what this image actually stages, and drop the entries for apps CE bakes
    # instead of preloading, so nothing advertises a preload that is not there.
    # Stock's OTHER stale entries are deliberately left alone: QuickOffice's
    # entry names a file that exists in no image, stock or CE, and QuickOffice
    # installs anyway — app-install scans the directory rather than trusting
    # these URLs, so they are advisory. Rewriting them would risk changing which
    # preloads actually install.
    mani = json.loads(sdata("./usr/palm/ipkgs/manifest.json").decode("utf-8"))
    cat_ver = cat_ipk_name.split("_")[1]
    BAKED_NOT_PRELOADED = ("com.palm.app.contacts", "com.palm.app.messaging")
    out = []
    for e in mani:
        if e.get("id") in BAKED_NOT_PRELOADED:
            log(f"  manifest: drop {e['id']} (baked, not preloaded)")
            continue
        if e.get("id") == "com.palm.app.enyo-findapps":
            e["version"] = cat_ver
            e["ipkgUrl"] = f"file:///usr/palm/ipkgs/{cat_ipk_name}"
            log(f"  manifest: catalog -> {cat_ver}")
        elif e.get("id") == "com.palm.app.maps":
            e["version"] = maps_ver
            e["ipkgUrl"] = f"file:///{MAPS_STAGE}/{maps_ipk_name}"
            e["iconUrl"] = f"file:///{MAPS_STAGE}/com.palm.app.maps-icon.png"
            log(f"  manifest: maps -> {maps_ver}")
        out.append(e)
    w("usr/palm/ipkgs/manifest.json",
      json.dumps(out, indent=1).encode("utf-8"), 0o644)

    # 10) core-apps suite : replay each community *-overwrite ipk. The shared
    # pmPostInstall.script family stages ONE subdir per package under
    # /media/cryptofs/<group>-overwrite/<pkg>/ holding:
    #   dest.txt      the absolute dir the package replaces/patches
    #   payload.tar.gz  whole-dir mode: extracted INTO dest after rm -rf
    #   files.txt + files.tar.gz  surgical mode: only the listed files change
    #   preserve.txt  subpaths whose ON-DEVICE content survives the replace —
    #                 at bake time "on-device" = pristine stock, so stock wins
    #   symlinks.txt  "relpath<TAB>target" links (cryptofs can't hold symlinks)
    #   db8-kinds/ db8-permissions/  kind/permission files for /etc/palm/db —
    #                 the postinst also putKinds them live; on a Doctor-fresh
    #                 device com.palm.configurator loads /etc/palm/db itself,
    #                 so baking the files is the complete replay
    # A dest under /media/cryptofs/apps/ means the stock app was cryptofs-
    # installed from a staged ipk: bake it as a ROOTFS app instead (the proven
    # maps/catalog pattern) and remove the stock staged ipk.
    def bake_overwrite_ipk(key):
        ipk = OVERWRITE_IPKS[key]
        d = ipk_extract_data(ipk, os.path.join(tmp, f"ow-{key}"))
        dests = glob.glob(os.path.join(d, "media/cryptofs/*-overwrite/*/dest.txt"))
        if len(dests) != 1:
            sys.exit(f"ERROR: {os.path.basename(ipk)}: expected exactly one "
                     f"staged dest.txt, found {len(dests)}")
        ov = os.path.dirname(dests[0])
        dest = open(dests[0]).read().strip()
        cryptofs_app = None
        if dest.startswith("/media/cryptofs/apps/"):
            destrel = dest[len("/media/cryptofs/apps/"):]
            if not destrel.startswith("usr/palm/applications/"):
                sys.exit(f"ERROR: {key}: unexpected cryptofs dest {dest}")
            cryptofs_app = os.path.basename(destrel)
        else:
            destrel = dest.lstrip("/")
        # stock /usr/palm/frameworks/enyo/1.0 is a SYMLINK to 0.10 — bake at
        # the real path so the flash never turns the link into a directory
        destrel = destrel.replace("usr/palm/frameworks/enyo/1.0/",
                                  "usr/palm/frameworks/enyo/0.10/", 1)
        log(f"tier: overwrite replay {os.path.basename(ipk)} -> /{destrel}")

        if os.path.exists(os.path.join(ov, "files.txt")):
            # surgical mode: only the listed files change; nothing is removed
            fdir = os.path.join(tmp, f"ow-{key}-files")
            os.makedirs(fdir)
            with tarfile.open(os.path.join(ov, "files.tar.gz")) as tf:
                tf.extractall(fdir, filter="data")
            listed = [ln.strip() for ln in open(os.path.join(ov, "files.txt"))
                      if ln.strip()]
            baked = bake_tree(fdir, destprefix=destrel)
            if {os.path.join(destrel, x) for x in listed} != baked:
                sys.exit(f"ERROR: {key}: files.txt does not match files.tar.gz")
        else:
            # whole-dir mode
            pdir = os.path.join(tmp, f"ow-{key}-payload")
            os.makedirs(pdir)
            with tarfile.open(os.path.join(ov, "payload.tar.gz")) as tf:
                tf.extractall(pdir, filter="data")
            stock_pfx = "./" + destrel + "/"
            stock_under = {n for n in stock_names if n.startswith(stock_pfx)}

            preserve = []
            pv = os.path.join(ov, "preserve.txt")
            if os.path.exists(pv):
                preserve = [ln.strip() for ln in open(pv) if ln.strip()]
            # a preserve path only "wins" if stock actually has content there
            preserved = [p for p in preserve
                         if any(n == stock_pfx + p or n.startswith(stock_pfx + p + "/")
                                for n in stock_under)]

            def under_preserved(rel):
                return any(rel == p or rel.startswith(p + "/") for p in preserved)

            baked = set()
            for dp, _dn, fns in os.walk(pdir):
                for fn in fns:
                    full = os.path.join(dp, fn)
                    rel = os.path.relpath(full, pdir)
                    if under_preserved(rel):
                        continue                      # stock wins
                    p = os.path.join(OUT_ROOT, destrel, rel)
                    os.makedirs(os.path.dirname(p), exist_ok=True)
                    if os.path.islink(full):
                        if os.path.lexists(p):
                            os.remove(p)
                        os.symlink(os.readlink(full), p)
                    else:
                        mode = 0o755 if (os.stat(full).st_mode & 0o111) else 0o644
                        shutil.copyfile(full, p)
                        os.chmod(p, mode)
                    baked.add(rel)
            if not baked:
                sys.exit(f"ERROR: {key}: empty payload")
            if "applications/" in destrel and "appinfo.json" not in baked:
                sys.exit(f"ERROR: {key}: app payload has no appinfo.json")
            sl = os.path.join(ov, "symlinks.txt")
            if os.path.exists(sl) and os.path.getsize(sl):
                for ln in open(sl):
                    if not ln.strip():
                        continue
                    rel, target = ln.rstrip("\n").split("\t", 1)
                    symlink(os.path.join(destrel, rel), target)
                    baked.add(rel)
            n_rm = 0
            for n in sorted(stock_under):
                rel = n[len(stock_pfx):]
                if rel in baked or under_preserved(rel):
                    continue
                removes.append(n[1:])
                n_rm += 1
            log(f"  {len(baked)} files baked, {n_rm} stock files removed"
                + (f", stock-preserved: {', '.join(preserved)}" if preserved else ""))

        # db8 kind/permission files -> /etc/palm/db, REPLACING the stock member
        # with the same basename wherever it lives (several sit in per-owner
        # subdirs, e.g. kinds/com.palm.app.phone/com.palm.phonecall); brand-new
        # ones land flat. Copied raw, exactly like the postinst's cp — the
        # owner-injection there is only for its live putKind call.
        for sub, base in (("db8-kinds", "etc/palm/db/kinds"),
                          ("db8-permissions", "etc/palm/db/permissions")):
            kd = os.path.join(ov, sub)
            if not os.path.isdir(kd):
                continue
            for fn in sorted(os.listdir(kd)):
                full = os.path.join(kd, fn)
                if not os.path.isfile(full):
                    continue
                cands = [n for n in stock_names
                         if n.startswith(f"./{base}/") and os.path.basename(n) == fn]
                if len(cands) > 1:
                    sys.exit(f"ERROR: {key}: ambiguous stock {sub} member {fn}: {cands}")
                rel = cands[0][2:] if cands else f"{base}/{fn}"
                wcopy(rel, full, 0o644)
        return cryptofs_app

    for key in sorted(OVERWRITE_IPKS):
        appid = bake_overwrite_ipk(key)
        if appid:
            remove_staged_ipk(appid)

    # 10b) Synergy Revival generic runtime (com.palm.synergy.generic).
    # Replay of its postinst, adapted to the baked image:
    #  - rootfs-overwrite tree -> baked at its real paths (transport binary,
    #    imtransport job, /var launch scripts, libpurple 2.14 + plugins, db8
    #    kinds/permissions/activities, ls2 roles, dbus launcher, _cloudcore)
    #  - its cryptofs-app payloads (cloud-auth, docviewer) -> baked as ROOTFS
    #    apps (the maps/catalog pattern)
    #  - its cryptofs-only payloads CANNOT be baked (the transport's ELF
    #    interpreter is hardcoded to /media/cryptofs/synergy-glibc/lib/
    #    ld-linux.so.3, and imwrap.sh bind-mounts /media/cryptofs/
    #    synergy-{purple-plugins,runtime} over /usr/lib on every launch — a
    #    contract later Preware-installed connectors rely on, so it must stay).
    #    They ship under /usr/palm/ce-seed/synergy/ and /etc/event.d/
    #    ce-synergy-seed copies them into cryptofs once per flash.
    #  - device-setup fixes: PmBtEngine BT-HFG byte patch, mediastream webm
    #    reroute (their own sh/awk script run on pristine stock), Thai font,
    #    gst opus/ogg/vpx/matroska/speex/audioresample plugins, bt-a2dp-fix
    #    job, db8-clean tool, and the skype/legacy-IM/google-legacy retire
    #    lists as image removals. The libWebKitLuna webm-MIME byte patch is
    #    applied in the version-prefix tier (same file, one write).
    #  - QuickOffice/Photos integration targets apps installed at first boot
    #    from stock staged ipks — those ipks are repacked here with the
    #    patches applied (webOS ipkg does not verify signatures).
    #  Skipped on purpose: whatsapp-e164 migration (live-db8 migration for
    #  EXISTING data — a fresh flash has none), videoplayer-webm's
    #  libmp-autoplug shim (breaks mp4 playback; postinst skips it too), and
    #  the gstreamer registry-cache cleanup (no cache exists on a fresh /var).
    log(f"tier: Synergy generic ({os.path.basename(IPK['synergy'])})")
    d = ipk_extract_data(IPK["synergy"], os.path.join(tmp, "synergy"))
    SREV = os.path.join(d, "media/cryptofs/synergy-revival")
    RO = os.path.join(SREV, "rootfs-overwrite", "com.palm.synergy.generic")
    DSDIR = os.path.join(SREV, "device-setup")
    if not os.path.isdir(RO) or not os.path.isdir(DSDIR):
        sys.exit("ERROR: synergy ipk missing rootfs-overwrite/device-setup staging")
    # everything under this rootfs dir is copied into /media/cryptofs/<top>/
    # once per flash by /etc/event.d/ce-cryptofs-seed (cryptofs is not in the
    # image and a healthy flash wipes it; it mounts late — finish post-start)
    SEED = "usr/palm/ce-seed/cryptofs"
    CRYPT_APP_PFX = "media/cryptofs/apps/usr/palm/applications/"
    syn_apps = []
    n_root = n_seed = 0
    for dp, _dn, fns in os.walk(RO):
        for fn in fns:
            full = os.path.join(dp, fn)
            rel = os.path.relpath(full, RO)
            if rel == ".symlinks":
                continue
            # com.palm.app.docviewer is permanently excluded (user decision
            # 2026-08-17): it was never meant to ship in the generic ipk.
            if rel.startswith(CRYPT_APP_PFX + "com.palm.app.docviewer/"):
                continue
            if rel.startswith(CRYPT_APP_PFX):
                tgt = "usr/palm/applications/" + rel[len(CRYPT_APP_PFX):]
                appid = rel[len(CRYPT_APP_PFX):].split("/", 1)[0]
                if appid not in syn_apps:
                    syn_apps.append(appid)
            elif rel.startswith("media/cryptofs/"):
                sub = rel[len("media/cryptofs/"):]
                if not sub.startswith(("synergy-glibc/", "synergy-runtime/")):
                    sys.exit(f"ERROR: synergy: unexpected cryptofs payload path {rel}")
                tgt = f"{SEED}/{sub}"
                n_seed += 1
            else:
                tgt = rel
                n_root += 1
            mode = 0o755 if (os.stat(full).st_mode & 0o111) else 0o644
            if tgt.startswith("var/") and tgt.endswith(".sh"):
                mode = 0o755          # the postinst chmods these explicitly
            wcopy(tgt, full, mode)
    log(f"  {n_root} rootfs files, {n_seed} seed files, apps baked: {', '.join(syn_apps)}")
    # .symlinks manifest: "abs-dst<TAB>target" (libpurple.so{,.0} -> 0.14.13,
    # replacing the stock links to 0.5.1)
    for ln in open(os.path.join(RO, ".symlinks")):
        if not ln.strip():
            continue
        dst, target = ln.rstrip("\n").split("\t", 1)
        symlink(dst.lstrip("/"), target)
    # seed copies of the generic purple-2 plugins: imwrap.sh bind-mounts
    # /media/cryptofs/synergy-purple-plugins OVER /usr/lib/purple-2 on every
    # transport launch, which would otherwise mask the baked plugins with an
    # empty dir. (The baked /usr/lib/purple-2 copies stay too — they are the
    # modernized stock files, and they are what a pre-mount reader sees.)
    p2 = os.path.join(RO, "usr/lib/purple-2")
    for fn in sorted(os.listdir(p2)):
        wcopy(f"{SEED}/synergy-purple-plugins/{fn}", os.path.join(p2, fn), 0o755)
    # modern glib for the transport (AddToImage/Synergy-Runtime): libpurple
    # 2.14 + imlibpurpletransport are built against the wpe glib staging
    # (needs e.g. g_malloc0_n, glib >= 2.24 — stock 3.0.5 glib lacks it). On
    # Herrie's devices the Atlas app's deviceroot supplies it via imwrap's
    # LD_LIBRARY_PATH; a CE device without Atlas gets it from the
    # synergy-runtime seed instead (readelf-verified closure: the five
    # g*-2.0 libs + libffi + libz; everything else resolves from
    # synergy-glibc or stock). Sourced from the Atlas reference deviceroot
    # wpe-252/lib with Herrie's permission.
    GLIBDIR = os.path.join(ATI, "Synergy-Runtime")
    if not os.path.isdir(GLIBDIR):
        sys.exit(f"ERROR: missing {GLIBDIR}")
    for fn in sorted(os.listdir(GLIBDIR)):
        wcopy(f"{SEED}/synergy-runtime/{fn}", os.path.join(GLIBDIR, fn), 0o755)
    # the bind-mount TARGET /usr/lib/synergy-runtime must pre-exist in the
    # rootfs: imwrap.sh's own mkdir -p fails on the read-only root (the
    # postinst created it with root remounted rw — a baked image has no
    # postinst). A placeholder file makes the flash create the dir; the bind
    # mount masks it at runtime. Confirmed live: without it the transport
    # loses libstdc++/libtidy ("cannot open shared object file").
    w("usr/lib/synergy-runtime/.keep",
      "webOS CE: bind-mount target for /media/cryptofs/synergy-runtime "
      "(see imwrap.sh); this placeholder only exists so the flash creates "
      "the directory on the read-only root.\n", 0o644)

    # imtransport starts on ls-hubd_private-ready, but cryptofs (where its
    # seeded glibc lives) mounts late in boot (finish post-start) — without a
    # gate the doomed launches burn the job's respawn limit (30/hour) before
    # the interpreter even exists. Wait in pre-start instead of failing.
    imt = open(os.path.join(RO, "etc/event.d/imtransport")).read()
    imt = sure_replace(
        imt, "exec /var/imdaemon.sh",
        "# webOS CE: cryptofs mounts late in boot (finish post-start) and the\n"
        "# transport's ELF interpreter lives there (seeded by ce-cryptofs-seed) —\n"
        "# wait for it so respawn isn't burned on launches that cannot succeed.\n"
        "pre-start script\n"
        "    i=0\n"
        "    while [ ! -f /media/cryptofs/synergy-glibc/lib/ld-linux.so.3 ] && [ $i -lt 90 ]; do\n"
        "        sleep 2\n"
        "        i=$((i+1))\n"
        "    done\n"
        "    # existence isn't enough: mapping a lib that cryptofs can't fully\n"
        "    # serve yet (mid-seed, or early after mount) SIGBUSes the transport\n"
        "    # in ld-linux. Full-read every runtime lib until two consecutive\n"
        "    # passes see the same byte count — complete and readable.\n"
        "    if [ ! -f /media/cryptofs/synergy-glibc/lib/ld-linux.so.3 ]; then\n"
        "        # exec'ing now would fail instantly and burn one of only 30 respawns\n"
        "        # per hour; with no second boot, exhausting them stops the job for\n"
        "        # good. Fail the pre-start instead and let ce-cryptofs-seed's kick\n"
        "        # restart us once the interpreter is actually there.\n"
        "        echo \"$(date 2>/dev/null) interpreter still absent -- not exec'ing\" \\\n"
        "            >> /var/log/imtransport-gate.log 2>/dev/null\n"
        "        exit 1\n"
        "    fi\n"
        "    prev=-1\n"
        "    i=0\n"
        "    while [ $i -lt 90 ]; do\n"
        "        cur=$(cat /media/cryptofs/synergy-glibc/lib/* \\\n"
        "                  /media/cryptofs/synergy-runtime/* \\\n"
        "                  /media/cryptofs/synergy-purple-plugins/* 2>/dev/null | wc -c)\n"
        "        if [ \"$cur\" -gt 0 ] && [ \"$cur\" = \"$prev\" ]; then break; fi\n"
        "        prev=$cur\n"
        "        sleep 2\n"
        "        i=$((i+1))\n"
        "    done\n"
        "end script\n"
        "\n"
        "exec /var/imdaemon.sh",
        "imtransport pre-start gate", count=1)
    w("etc/event.d/imtransport", imt, 0o644)

    # That gate (~80s on a first-boot-free boot: cryptofs mount + two full
    # reads) is long enough for something to call com.palm.imlibpurple first
    # -- the transport's own loginstate activities, or the accounts service's
    # onEnabled -- so ls-hubd launches an on-demand copy, which takes
    # imwrap.sh's singleton lock. imwrap.sh then made the resident launch
    # exit 0, so upstart respawned it through the whole gate again every
    # ~32s (re-reading the 31MB runtime each time) until the 30/hour limit
    # stopped the job, leaving only the on-demand copy -- which idles out as
    # soon as every account is offline, with nothing resident behind it.
    # Measured on 600056 with webOS Chat installed: every boot with an IM
    # account. Upstream starts the job straight at ls-hubd_private-ready and
    # usually wins the race; CE's gate is what opened it. Fix: the resident
    # launch (IM_RESIDENT, set by imdaemon.sh) stays up as the job's main
    # process and takes over when the on-demand copy exits.
    imw = open(os.path.join(RO, "var/imwrap.sh")).read()
    imw = sure_replace(
        imw,
        '    echo "$(date -Iseconds 2>/dev/null) imwrap.sh: already running as pid $OLDPID, not starting a second instance" >> "$LOG"\n'
        '    exit 0\n',
        # identical to packages/webos-chat/imwrap-resident-wait.block and the
        # upstream imlibpurpleservice change sent to Herrie
        open(os.path.join(PROJ, 'packages/webos-chat/imwrap-resident-wait.block')).read(),
        "imwrap.sh resident-launch wait", count=1)
    w("var/imwrap.sh", imw, 0o755)

    # once-per-flash cryptofs seeding + an unconditional kick for imtransport.
    # Generic: every dir under /usr/palm/ce-seed/cryptofs/ is merged into
    # /media/cryptofs/<same name> (synergy-glibc/-runtime/-purple-plugins for
    # the transport's hardcoded interpreter + imwrap.sh bind-mount contract,
    # and apps/ for content merged into the cryptofs app store, e.g. the
    # LunaCE tweak definitions).
    w("etc/event.d/ce-cryptofs-seed",
      "# ce-cryptofs-seed — webOS CE: content that must live on /media/cryptofs\n"
      "# (which survives flashes but is NOT in the image): the Synergy transport's\n"
      "# glibc/runtime/plugins (hardcoded ELF interpreter path + imwrap.sh's bind\n"
      "# mounts — a contract Preware-installed connectors rely on) and additions to\n"
      "# the cryptofs app store (LunaCE tweak definitions).\n"
      "#\n"
      "# Hardened after a real failure: (a) a bare [ -d /media/cryptofs ] passes on\n"
      "# the UNMOUNTED mountpoint, so gate on /proc/mounts and poll — cryptofs\n"
      "# mounts late in boot; (b) the once-per-flash /var flag is NOT proof the\n"
      "# content exists — cryptofs can be re-initialized underneath it (a dirty\n"
      "# hard reboot makes setup_cryptofs rebuild the store), so ALSO self-heal\n"
      "# every boot by copying any seed file missing from the target (cheap: just\n"
      "# stats when nothing is missing). The flag alone still forces one full\n"
      "# overwrite per flash so a re-flash refreshes changed files. Finally, kick\n"
      "# imtransport in case it exhausted its respawn limit waiting on the seed.\n"
      "#\n"
      "# Hardened again after flash 600009 lost the ENTIRE seed on first boot:\n"
      "# on a fresh flash /media/cryptofs appears in /proc/mounts ~100s before the\n"
      "# store actually accepts writes, so every mkdir/cp in that window failed and\n"
      "# the job still exited 0 and set the flag (the ipkg seeding in\n"
      "# org.webosinternals.ipkgservice's pre-start died in the same window — that\n"
      "# is the real cause of \"Preware has no feeds until the next reboot\").\n"
      "# A second boot always repaired it, which is why this only surfaced once the\n"
      "# OOBE stopped rebooting. So: (1) probe for an actual WRITE, not just the\n"
      "# mount; (2) VERIFY every seed file landed and retry if not; (3) only set the\n"
      "# flag once verified; (4) log to $LOG — a silent job cannot be diagnosed;\n"
      "# (5) also run at first-use-finished, which is always well clear of the\n"
      "# window. Cross-check: any CE job writing to cryptofs needs this gate.\n"
      "\n"
      "start on stopped finish\n"
      "start on first-use-finished\n"
      "# Third chance on purpose: the first-use-finished emit is backgrounded from\n"
      "# a LunaSysMgr that immediately calls exit(0), so it is fire-and-forget and\n"
      "# can be lost -- and this job is the one everything else depends on.\n"
      "# `started LunaSysMgr` comes from upstart's own bookkeeping and cannot be.\n"
      "start on started LunaSysMgr\n"
      "\n"
      "console none\n"
      "\n"
      "script\n"
      "    # The seed is one xz tar (bake.py packs /usr/palm/ce-seed/cryptofs at the\n"
      "    # end of the bake, to keep / under 90% used) plus a list of what is in\n"
      "    # it: md5, size, path. /usr/bin/xz is a minimal decoder (stdin to stdout).\n"
      "    SEEDX=/usr/palm/ce-seed/cryptofs.tar.xz\n"
      "    LIST=/usr/palm/ce-seed/cryptofs.list\n"
      "    HEAL=/media/cryptofs/.ce-seed-heal\n"
      "    sz() { ls -ln \"$1\" 2>/dev/null | awk '{print $5}'; }\n"
      "    # every seed path whose size in cryptofs is not the seed's\n"
      "    miss() {\n"
      "        while read _m _s _p; do\n"
      "            [ \"$(sz \"/media/cryptofs/$_p\")\" = \"$_s\" ] || echo \"$_p\"\n"
      "        done < \"$LIST\"\n"
      "    }\n"
      "    # cheap (no reads): is every seed file at least there?\n"
      "    seed_present() {\n"
      "        [ -f \"$LIST\" ] || return 0\n"
      "        while read _m _s _p; do\n"
      "            [ -f \"/media/cryptofs/$_p\" ] || return 1\n"
      "        done < \"$LIST\"\n"
      "        return 0\n"
      "    }\n"
      "    FLAG=/var/luna/preferences/ce-cryptofs-seeded\n"
      "    LOG=/var/log/ce-cryptofs-seed.log\n"
      "    log() { echo \"$(date 2>/dev/null) $*\" >> \"$LOG\" 2>/dev/null; }\n"
      "    # Two other jobs depend on this one and have no retry of their own, so\n"
      "    # kick them on EVERY exit path -- they used to sit after the early\n"
      "    # `exit 0`s, which silently forfeited Preware's feeds and the Synergy\n"
      "    # transport whenever the seed bailed.\n"
      "    #\n"
      "    # SPLIT (600018 live finding): these two kicks have completely\n"
      "    # different dependencies, and bundling them cost Preware 86 seconds.\n"
      "    # kick_ipkg only needs cryptofs to be WRITABLE -- the feed configs are\n"
      "    # ~1KB of echo. kick_imtransport needs the 31MB synergy payload to be\n"
      "    # fully copied (its ELF interpreter lives there). Bundled at the end of\n"
      "    # the job, the feeds were held hostage by a copy they do not depend on:\n"
      "    # on 600018 OOBE finished 14:00:09, the user opened Preware 14:00:56 to\n"
      "    # an empty feed list, and the configs were not written until 14:01:35.\n"
      "    # (Why they need rewriting at all: ipkgservice's own pre-start DID seed\n"
      "    # them at 13:55:18, but the cryptofs store is re-initialized during\n"
      "    # first-use, which wiped them -- and its job was already running, so no\n"
      "    # trigger ever re-ran that pre-start. This kick is the only repair.)\n"
      "    kick_ipkg() {\n"
      "        # Gate on BOTH halves of what preware-seed.sh provides. It used to\n"
      "        # test arch.conf alone, which was fine while Preware was BAKED (its\n"
      "        # postinst never ran, so no feeds ever existed and the seed always\n"
      "        # fired). As a PRELOAD its postinst writes arch.conf itself, so that\n"
      "        # gate started short-circuiting and the ipkg STATUS stanzas for the\n"
      "        # still-baked packages were never seeded -- caught on 600037:\n"
      "        # arch.conf 13:33 (postinst), govnah/synergy stanzas 0. The script is\n"
      "        # idempotent, so running it when either half is missing is safe.\n"
      "        _need=0\n"
      "        [ -f /media/cryptofs/apps/etc/ipkg/arch.conf ] || _need=1\n"
      "        # Every CE stanza, not two: a first-boot write race drops one at\n"
      "        # random (Calculator on 600126), and this is what puts it back.\n"
      "        sh /usr/palm/ce-seed/preware-seed.sh check || _need=1\n"
      "        if [ \"$_need\" = 1 ]; then\n"
      "            log \"seeding Preware feeds + CE status stanzas (its own postinst logic)\"\n"
      "            sh /usr/palm/ce-seed/preware-seed.sh >> \"$LOG\" 2>&1 \\\n"
      "                || log \"preware-seed.sh FAILED\"\n"
      "            if [ -f /media/cryptofs/apps/etc/ipkg/arch.conf ]; then\n"
      "                log \"feeds seeded: $(ls /media/cryptofs/apps/etc/ipkg/ | wc -l) files\"\n"
      "            else\n"
      "                log \"feeds STILL absent after seeding\"\n"
      "            fi\n"
      "        fi\n"
      "    }\n"
      "    # initctl start BLOCKS until the job settles, and `|| true` does not\n"
      "    # help a hang. Two ways it hangs here: ipkgservice has no `respawn`\n"
      "    # any more, so its exec'd process exits at once (the hub owns the bus\n"
      "    # name) and the job never reaches a state initctl returns on; and\n"
      "    # imtransport's pre-start waits up to ~180s for the cryptofs\n"
      "    # interpreter. Seen live on 600020: this job sat in do_wait on a\n"
      "    # blocked `initctl start org.webosinternals.ipkgservice` for 7+\n"
      "    # minutes having copied NOTHING, so the Synergy runtime never seeded.\n"
      "    # Fire and forget, with a bounded wait -- same shape as the wallpaper\n"
      "    # job's lsq().\n"
      "    kick_bg() {\n"
      "        /sbin/initctl \"$@\" > /dev/null 2>&1 &\n"
      "        _kp=$!\n"
      "        _i=0\n"
      "        while [ $_i -lt 10 ] && kill -0 $_kp 2>/dev/null; do\n"
      "            sleep 1\n"
      "            _i=$((_i+1))\n"
      "        done\n"
      "        kill $_kp 2>/dev/null || true\n"
      "        return 0\n"
      "    }\n"
      "    kick_imtransport() {\n"
      "        kick_bg start imtransport\n"
      "    }\n"
      "    # KNOWN-ISSUES #1: Preware's postinst deletes\n"
      "    # /var/palm/event.d/org.webosinternals.ipkgservice, then seconds later\n"
      "    # `cp`s it back IN PLACE and calls `start` ~25ms after that. upstart\n"
      "    # watches that directory and re-reads on change, so it can catch the\n"
      "    # file PARTIALLY WRITTEN (\"unable to read: Invalid argument\"). The\n"
      "    # job then has no valid definition: it sits (stop) waiting, `start` is\n"
      "    # a no-op, Preware has no backend until the device is rebooted, and a\n"
      "    # power-menu Luna Restart taken in that state can freeze the device.\n"
      "    # Fires ~1 boot in 6 (600056).\n"
      "    #\n"
      "    # The write itself is not ours to fix: it lives in Preware's own\n"
      "    # signed ipk, and a Preware updated from the feed later would\n"
      "    # reintroduce it regardless. So REPAIR it, the way the postinst\n"
      "    # should have written it -- temp file OUTSIDE the watched directory\n"
      "    # but on the same filesystem (/var), then mv. rename(2) is atomic, so\n"
      "    # upstart's inotify sees either the old file or the complete new one,\n"
      "    # never a half-written one, and re-reads a valid job.\n"
      "    #\n"
      "    # Waits for the preload pass to install Preware first: our job and\n"
      "    # that pass are both triggered around first-use-finished and the order\n"
      "    # is not guaranteed. Costs nothing on a healthy boot -- it returns on\n"
      "    # the first probe as soon as the service is running.\n"
      "    repair_ipkgservice() {\n"
      "        _sid=org.webosinternals.ipkgservice\n"
      "        _src=/media/cryptofs/apps/usr/palm/applications/org.webosinternals.preware/upstart/$_sid\n"
      "        _dst=/var/palm/event.d/$_sid\n"
      "        _tmp=/var/palm/.ce-$_sid.job\n"
      "        _fixed=0\n"
      "        # Wait for the preload pass to install Preware: our job and that\n"
      "        # pass are both triggered around first-use-finished, in no\n"
      "        # guaranteed order. Bounded, and skipped entirely once the file\n"
      "        # is there.\n"
      "        _i=0\n"
      "        while [ $_i -lt 18 ] && [ ! -f \"$_src\" ]; do\n"
      "            sleep 5\n"
      "            _i=$((_i+1))\n"
      "        done\n"
      "        if [ ! -f \"$_src\" ]; then\n"
      "            log \"ipkgservice: Preware never installed a job file -- nothing to repair\"\n"
      "            return 0\n"
      "        fi\n"
      "        # POLL, do not check once. Two different faults leave this job\n"
      "        # dead, and the second one lands AFTER the seed finishes:\n"
      "        #\n"
      "        #  1. partial job file (KNOWN-ISSUES #1) -- Preware cp\'s the job\n"
      "        #     into the watched directory and upstart reads it half\n"
      "        #     written. The job is then unusable and `start` is a no-op.\n"
      "        #  2. respawn storm (seen on 600064) -- the D-Bus hub activates\n"
      "        #     ipkgservice itself, so the instance upstart spawns finds the\n"
      "        #     bus name already owned and exits at once. upstart respawns,\n"
      "        #     it exits, and 11 rounds later: `respawn_count: 11 >\n"
      "        #     respawn_limit: 10 / respawning too fast, stopped`, leaving\n"
      "        #     (stop) waiting. The job file is INTACT in this case.\n"
      "        #\n"
      "        # A single early check missed #2 entirely on 600064: the service\n"
      "        # was running when we looked and stormed a minute later. So keep\n"
      "        # looking for ~3 minutes past the seed, rewrite the file only when\n"
      "        # it actually differs from Preware's copy, and `start` in either\n"
      "        # case -- a manual start is also what clears a respawn-limit stop.\n"
      "        _i=0\n"
      "        while [ $_i -lt 12 ]; do\n"
      "            _st=$(/sbin/initctl status $_sid 2>&1)\n"
      "            case \"$_st\" in\n"
      "                *\"(start) running\"*)\n"
      "                    if [ \"$_fixed\" = 1 ]; then\n"
      "                        log \"  ipkgservice resident again: $_st\"\n"
      "                    fi\n"
      "                    return 0\n"
      "                    ;;\n"
      "            esac\n"
      "            # Give it a moment to settle on the first look: on a healthy\n"
      "            # boot the job is usually mid-start when we arrive.\n"
      "            # Cap the ATTEMPTS but keep POLLING: while the hub-activated\n"
      "            # instance owns the bus name, every start re-runs the same\n"
      "            # futile 10-respawn cycle, so hammering it for three minutes\n"
      "            # just fills the log. Three tries, then watch quietly in case\n"
      "            # it settles on its own.\n"
      "            if [ $_i -gt 0 ] && [ \"${_tries:-0}\" -lt 3 ]; then\n"
      "                _tries=$((${_tries:-0}+1))\n"
      "                log \"REPAIRING ipkgservice (attempt $_tries): $_st\"\n"
      "                if [ \"$(wc -c < \"$_dst\" 2>/dev/null)\" != \"$(wc -c < \"$_src\" 2>/dev/null)\" ]; then\n"
      "                    log \"  job file differs from Preware's copy -- rewriting atomically\"\n"
      "                    if cp -f \"$_src\" \"$_tmp\" 2>/dev/null && mv -f \"$_tmp\" \"$_dst\" 2>/dev/null; then\n"
      "                        log \"  job file replaced\"\n"
      "                    else\n"
      "                        log \"  job rewrite FAILED -- left alone\"\n"
      "                        rm -f \"$_tmp\" 2>/dev/null\n"
      "                    fi\n"
      "                else\n"
      "                    log \"  job file is intact -- respawn-limit stop, not a partial write\"\n"
      "                fi\n"
      "                kick_bg start $_sid\n"
      "                _fixed=1\n"
      "            fi\n"
      "            sleep 15\n"
      "            _i=$((_i+1))\n"
      "        done\n"
      "        log \"ipkgservice STILL not resident after repair attempts: $(/sbin/initctl status $_sid 2>&1)\"\n"
      "        log \"  -- Preware may still answer (the hub activates it), but a\"\n"
      "        log \"     power-menu Luna Restart is risky in this state\"\n"
      "    }\n"
      "    kick_dependents() { kick_ipkg; kick_imtransport; repair_ipkgservice; }\n"
      "    # Settled-system fast path. `start on started LunaSysMgr` is a\n"
      "    # deliberate third chance (the first-use-finished emit can be lost),\n"
      "    # but restartLuna re-fires it on EVERY power-menu Luna Restart, for\n"
      "    # the life of the device. On 600042 a Luna Restart taken ~4min into\n"
      "    # the first boot landed in the middle of the first-boot job sequence\n"
      "    # and upstart took a SIGSEGV in job_handle_event_finished -- handling\n"
      "    # a job COMPLETING. ce-default-wallpaper had finished 2s earlier and\n"
      "    # ce-register-ipk-handler ran 9s later; this job is the one with no\n"
      "    # fast exit of its own. upstart then re-execs and loses its job table,\n"
      "    # so respawn silently stops and the next daemon to die stays dead.\n"
      "    # Not reproducible on a settled device (3/3 clean Luna Restarts), so\n"
      "    # this does not claim to fix it -- it just stops a job with nothing\n"
      "    # left to do from running concurrently with that cascade. Every retry\n"
      "    # path is preserved: this only fires when the flag is set AND both\n"
      "    # dependents are actually satisfied.\n"
      "    if [ -f \"$FLAG\" ] \\\n"
      "       && seed_present \\\n"
      "       && [ -f /media/cryptofs/apps/etc/ipkg/arch.conf ] \\\n"
      "       && sh /usr/palm/ce-seed/preware-seed.sh check \\\n"
      "       && pidof imtransport > /dev/null 2>&1 \\\n"
      "       && case \"$(/sbin/initctl status org.webosinternals.ipkgservice 2>&1)\" in \\\n"
      "            *\"(start) running\"*) true ;; *) false ;; esac; then\n"
      "        exit 0\n"
      "    fi\n"
      "    if [ ! -f \"$SEEDX\" ] || [ ! -f \"$LIST\" ]; then kick_dependents; exit 0; fi\n"
      "    # Do NOTHING until first use is finished, and get out of the way FAST.\n"
      "    # The cryptofs store is re-initialized during first-use, so anything\n"
      "    # seeded before that is wiped -- the work is not merely wasted, it is\n"
      "    # actively harmful: this job's 5-attempt retry loop takes minutes, and\n"
      "    # while it runs upstart considers the job RUNNING and silently DROPS\n"
      "    # the `start on first-use-finished` trigger, which is the one run that\n"
      "    # would have stuck. Seen live on 600019: job started 14:45:45, still\n"
      "    # looping when first-use-finished fired at 14:52:54 (upstart started\n"
      "    # ce-language-patches on that event and not this job), so NOTHING was\n"
      "    # ever seeded -- no feeds, no stanzas, no synergy runtime. 600018 only\n"
      "    # escaped because its early run happened to die after 48s, leaving the\n"
      "    # job idle in time to catch the trigger. Exiting immediately makes that\n"
      "    # luck into a guarantee. On later (post-OOBE) boots the flag exists, so\n"
      "    # the ordinary `stopped finish` self-heal pass still runs.\n"
      "    if [ ! -f /var/luna/preferences/ran-first-use ]; then\n"
      "        log \"first use not finished -- deferring to first-use-finished\"\n"
      "        exit 0\n"
      "    fi\n"
      "    i=0\n"
      "    while ! grep -q \" /media/cryptofs \" /proc/mounts && [ $i -lt 60 ]; do\n"
      "        sleep 5\n"
      "        i=$((i+1))\n"
      "    done\n"
      "    if ! grep -q \" /media/cryptofs \" /proc/mounts; then\n"
      "        log \"cryptofs never mounted -- nothing seeded\"\n"
      "        kick_dependents\n"
      "        exit 0\n"
      "    fi\n"
      "    # mounted != writable, and a probe in a scratch directory does not\n"
      "    # prove the store is USABLE. Probe the thing everything downstream\n"
      "    # actually needs: /media/cryptofs/apps, the app-store root. It is\n"
      "    # created inside the encrypted store (the image ships only the bare\n"
      "    # /media/cryptofs mountpoint), and if it is absent the stock preload\n"
      "    # pass fails EVERY package and retries on a 3s sleep forever -- the\n"
      "    # device sits on the pulsing logo and never reaches the launcher.\n"
      "    #\n"
      "    # Seen for real on the 600060 flash (2026-08-29): /media/internal is\n"
      "    # VFAT mounted errors=remount-ro, and an unclean entry into recovery\n"
      "    # left it dirty, so the Doctor\'s AppDeletion stage mounted it, went\n"
      "    # read-only, failed ~17,700 removals, IGNORED every one of them and\n"
      "    # reported the flash successful. The store came up half-wiped: tmp\n"
      "    # and the browser caches survived, apps did not, and nothing recreated\n"
      "    # it. The old probe passed in 0s (a scratch mkdir works fine) and the\n"
      "    # very next line was `mkdir failed: apps`.\n"
      "    #\n"
      "    # mkdir -p is idempotent, so on a healthy flash this is a no-op stat.\n"
      "    i=0\n"
      "    had_apps=1\n"
      "    [ -d /media/cryptofs/apps ] || had_apps=0\n"
      "    while [ $i -lt 60 ]; do\n"
      "        if mkdir -p /media/cryptofs/apps/usr/lib/ipkg 2>/dev/null \\\n"
      "           && touch /media/cryptofs/apps/.ce-seed-probe 2>/dev/null; then\n"
      "            rm -f /media/cryptofs/apps/.ce-seed-probe 2>/dev/null\n"
      "            break\n"
      "        fi\n"
      "        sleep 5\n"
      "        i=$((i+1))\n"
      "    done\n"
      "    if [ $i -ge 60 ]; then\n"
      "        log \"cryptofs mounted but the app-store root is not creatable\"\n"
      "        log \"  -- the store is damaged; Preware and every preload will fail\"\n"
      "        kick_dependents\n"
      "        exit 0\n"
      "    fi\n"
      "    log \"cryptofs usable after $((i*5))s of probing\"\n"
      "    if [ \"$had_apps\" = 0 ]; then\n"
      "        log \"REPAIRED: /media/cryptofs/apps was MISSING and has been created\"\n"
      "        log \"  -- the flash did not wipe the app store cleanly (check the\"\n"
      "        log \"     Doctor log for AppDeletion \'Read-only file system\')\"\n"
      "    fi\n"
      "    # FIRST, before the big copy: repair the ipkg feed config. This is the\n"
      "    # difference between Preware working the moment the user reaches the\n"
      "    # launcher and Preware looking broken for a minute and a half.\n"
      "    kick_ipkg\n"
      "    did=0\n"
      "    attempt=0\n"
      "    while [ $attempt -lt 5 ]; do\n"
      "        attempt=$((attempt+1))\n"
      "        if [ ! -f \"$FLAG\" ]; then\n"
      "            # fresh flash (or /var wiped): unpack the whole seed over cryptofs\n"
      "            if xz < \"$SEEDX\" | tar xf - -C /media/cryptofs 2>/dev/null; then\n"
      "                did=1\n"
      "            else\n"
      "                log \"unpacking the seed failed\"\n"
      "            fi\n"
      "        fi\n"
      "        # SIZE, not existence: a write that dies midway leaves a truncated\n"
      "        # file that passes [ -f ] and then SIGBUSes the transport in\n"
      "        # ld-linux when it mmaps a library shorter than its headers claim.\n"
      "        # Anything missing or the wrong size: unpack once more to the side\n"
      "        # and copy just those files.\n"
      "        missing=$(miss | wc -l)\n"
      "        if [ \"$missing\" -gt 0 ]; then\n"
      "            log \"$missing seed file(s) missing or the wrong size -- restoring them\"\n"
      "            rm -rf \"$HEAL\"\n"
      "            if mkdir -p \"$HEAL\" && xz < \"$SEEDX\" | tar xf - -C \"$HEAL\" 2>/dev/null; then\n"
      "                miss | while IFS= read -r p; do\n"
      "                    mkdir -p \"/media/cryptofs/$(dirname \"$p\")\" 2>/dev/null\n"
      "                    cp -f \"$HEAL/$p\" \"/media/cryptofs/$p\" 2>/dev/null\n"
      "                done\n"
      "                did=1\n"
      "            else\n"
      "                log \"unpacking the seed to $HEAL failed\"\n"
      "            fi\n"
      "            rm -rf \"$HEAL\"\n"
      "            missing=$(miss | wc -l)\n"
      "        fi\n"
      "        if [ \"$missing\" -eq 0 ]; then\n"
      "            log \"seed verified complete on attempt $attempt\"\n"
      "            mkdir -p /var/luna/preferences && touch \"$FLAG\"\n"
      "            break\n"
      "        fi\n"
      "        log \"attempt $attempt: $missing seed file(s) still missing -- retrying\"\n"
      "        sleep 10\n"
      "    done\n"
      "    # SmartKeyService started long before cryptofs, found no dictionaries and\n"
      "    # loads them only at start. Its job respawns it with no limit.\n"
      "    if [ \"$did\" = 1 ] && killall SmartKeyService 2>/dev/null; then\n"
      "        log \"restarted SmartKeyService to load its dictionaries\"\n"
      "    fi\n"
      "    kick_dependents\n"
      "end script\n", 0o644)

    # retire lists -> image removals (expanded precisely against stock names)
    n_ret = 0
    for e in SYNERGY_RETIRE:
        pfx = "./" + e.lstrip("/")
        members = sorted(n for n in stock_names
                         if n == pfx or n.startswith(pfx + "/"))
        if not members:
            log(f"  note: retire target has no stock file members (skipped): {e}")
            continue
        removes.extend(n[1:] for n in members)
        n_ret += len(members)
    log(f"  retired {n_ret} stock members (skype / legacy-IM / google-legacy)")

    # device-setup: PmBtEngine BT-HFG gate patch (1 byte: the Skype-transport
    # branch at 119792 becomes unconditional, 0x0a -> 0xea in the B->BAL word)
    btb = bytearray(sdata("./usr/bin/PmBtEngine"))
    if bytes(btb[119792:119796]) != b"\x31\x00\x00\x0a":
        sys.exit("ERROR: PmBtEngine bytes at 119792 are not the expected "
                 "pre-patch value — unknown build, refusing to patch")
    btb[119795] = 0xEA
    w("usr/bin/PmBtEngine", bytes(btb), 0o755)

    # device-setup: mediastream webm/mkv reroute — run their own pure-sh/awk
    # patch script against pristine stock; verify its patched markers landed
    for msrel in ("usr/palm/frameworks/mediastream/submission/24mediastream.js",
                  "usr/palm/frameworks/mediastream/submission/24/concatenated.js",
                  "usr/palm/frameworks/mediastream/submission/24/javascript/StreamingPlayEngine.js"):
        msp = os.path.join(tmp, "mediastream", os.path.basename(msrel))
        os.makedirs(os.path.dirname(msp), exist_ok=True)
        with open(msp, "wb") as f:
            f.write(sdata("./" + msrel))
        subprocess.run(["sh", os.path.join(DSDIR, "videoplayer-webm/src/patch-mediastream.sh"),
                        msp], check=True, stdout=subprocess.DEVNULL)
        msdata = open(msp, "rb").read()
        if b"video/ogg" not in msdata or b"_msrc" not in msdata:
            sys.exit(f"ERROR: mediastream patch did not take on {msrel}")
        w(msrel, msdata, 0o644)

    # device-setup: Thai font fallback, gst codec plugins, db8-clean, bt-a2dp
    wcopy("usr/share/fonts/HeiT_nb.ttf",
          os.path.join(DSDIR, "fonts/NotoSansThai-Regular.ttf"), 0o644)
    wcopy("usr/lib/libopus.so.0",
          os.path.join(DSDIR, "gst-opus-codec/prebuilt/libopus.so.0"), 0o644)
    symlink("usr/lib/libopus.so", "libopus.so.0")
    for sub, so in (("gst-opus-codec", "libgstopus.so"),
                    ("gst-opus-codec", "libgstogg.so"),
                    ("gst-plugins-base-audioresample", "libgstaudioresample.so"),
                    ("gst-video-codecs", "libgstvpx.so"),
                    ("gst-video-codecs", "libgstmatroska.so"),
                    ("gst-video-codecs", "libgstspeex.so")):
        wcopy(f"usr/lib/gstreamer-0.10/{so}",
              os.path.join(DSDIR, sub, "prebuilt", so), 0o644)
    wcopy("usr/local/bin/db8-clean.sh",
          os.path.join(DSDIR, "db8-maintenance/db8-clean.sh"), 0o755)
    wcopy("usr/sbin/bt-a2dp-fix.sh",
          os.path.join(DSDIR, "bt-a2dp-fix/bt-a2dp-fix.sh"), 0o755)
    wcopy("etc/event.d/bt-a2dp-fix",
          os.path.join(DSDIR, "bt-a2dp-fix/bt-a2dp-fix.upstart"), 0o644)

    # QuickOffice + Photos app integration: the targets are installed at first
    # boot from stock staged ipks — repack those ipks with the patches applied.
    def run_patch(cwd, patchfile, args=(), target=None):
        """Apply a unified diff strictly, then prove it landed.

        No -f (which used to force through rejected hunks in silence) and
        --fuzz=0 unless the caller asks for fuzz explicitly (Utils.js needs
        it for two whitespace-only context lines). Afterwards every '+' line
        of the patch must be present in the patched file, so a hunk that
        applied at a fuzzy offset into the wrong place cannot pass unnoticed.
        """
        args = list(args)
        if not any(a.startswith("--fuzz") or a == "-F" for a in args):
            args.append("--fuzz=0")
        cmd = ["patch", "-s", "--batch", *args]
        if target:
            cmd.append(target)
        else:
            cmd[1:1] = ["-p1"]
        text = open(patchfile, encoding="utf-8", errors="replace").read()
        with open(patchfile, "rb") as pf:
            r = subprocess.run(cmd, cwd=cwd, stdin=pf, capture_output=True)
        if r.returncode != 0:
            sys.exit(f"ERROR: patch {os.path.basename(patchfile)} failed in {cwd}:\n"
                     + r.stdout.decode() + r.stderr.decode())
        # added lines per target file
        added, cur = {}, None
        for ln in text.splitlines():
            if ln.startswith("+++ "):
                hdr = ln[4:].split("\t")[0].strip()
                cur = target or (hdr[2:] if hdr.startswith("b/") else hdr)
                added.setdefault(cur, [])
            elif cur and ln.startswith("+") and not ln.startswith("+++"):
                added[cur].append(ln[1:])
        for fn, lines in added.items():
            body = open(os.path.join(cwd, fn), encoding="utf-8", errors="replace").read()
            missing = [l for l in lines if l.strip() and l not in body]
            if missing:
                sys.exit(f"ERROR: patch {os.path.basename(patchfile)}: {len(missing)} "
                         f"added line(s) not found in {fn} after apply, e.g. "
                         f"{missing[0][:80]!r}")
        log(f"  patch {os.path.basename(patchfile)}: applied, "
            f"{sum(len(v) for v in added.values())} added line(s) verified")

    def repack_staged_ipk(member, appid, edit_fn):
        wd = os.path.join(tmp, "repack-" + appid)
        ar = os.path.join(wd, "ar")
        os.makedirs(ar)
        orig = os.path.join(ar, "orig.ipk")
        with open(orig, "wb") as f:
            f.write(sdata(member))
        order = subprocess.run(["ar", "t", orig], capture_output=True,
                               text=True, check=True).stdout.split()
        subprocess.run(["ar", "x", "orig.ipk"], cwd=ar, check=True)
        datadir = os.path.join(wd, "data")
        os.makedirs(datadir)
        with tarfile.open(os.path.join(ar, "data.tar.gz")) as tf:
            tf.extractall(datadir, filter="data")
        approot = os.path.join(datadir, "usr/palm/applications", appid)
        if not os.path.isdir(approot):
            sys.exit(f"ERROR: {member}: no {appid} app dir in payload")
        edit_fn(approot)
        # an app installed from a staged ipk shows the vendor in its appinfo
        for rel in hp_wording.vendor_tree(datadir):
            log(f"  vendor  {rel} -> {hp_wording.VENDOR}")
        # deterministic repack — fixed member order and mtimes (patch/copy
        # stamp build-time mtimes on the edited files), no gzip timestamp,
        # ar D-mode: the same jar + patches must yield byte-identical ipks
        subprocess.run(["tar", "--sort=name", "--mtime=@1324497600",
                        "--numeric-owner", "--owner=0", "--group=0",
                        "-cf", os.path.join(ar, "data.tar"), "."],
                       cwd=datadir, check=True)
        subprocess.run(["gzip", "-n", "-9", "-f", os.path.join(ar, "data.tar")],
                       check=True)
        newipk = os.path.join(wd, "new.ipk")
        subprocess.run(["ar", "rcD", newipk, *order], cwd=ar, check=True)
        w(member[2:], open(newipk, "rb").read(), 0o644)
        log(f"  repacked staged ipk with integration patches: {member[2:]}")

    def bump_app_version(approot, old, new):
        """Rewrite the app's declared version in every appinfo.json it ships —
        the base one and each resources/<locale>/ overlay, which carry their own
        copy of the field.

        This is what Device Info's More Info > Software list shows for these
        apps: they install into /media/cryptofs/apps, and LunaSysMgr only
        substitutes the platform version ("3.1.0") for trusted Palm apps living
        under /usr. So a cryptofs app shows whatever its appinfo says, and CE's
        touched ones should not still say 3.0.

        Deliberately NOT touched: the ipk filename, its control Version, and the
        preload manifest.json. app-install compares the staged ipk's FILENAME
        version against the installed ipkg version to decide whether to install;
        moving one without the others is how you get a package that reinstalls
        on every boot. The ipkg package version stays stock; the app's own
        declared version is what changes.
        """
        n = 0
        for dp, _, fns in os.walk(approot):
            for fn in fns:
                if fn != "appinfo.json":
                    continue
                p = os.path.join(dp, fn)
                text = open(p, encoding="utf-8").read()
                if f'"{old}"' not in text:
                    continue
                open(p, "w", encoding="utf-8").write(text.replace(f'"{old}"', f'"{new}"'))
                n += 1
        if n == 0:
            sys.exit(f"ERROR: bump_app_version: no appinfo.json under {approot} "
                     f"declares version {old}")
        log(f"  app version {old} -> {new} in {n} appinfo.json file(s)")

    QOI = os.path.join(DSDIR, "quickoffice-integration")

    def edit_qo(approot):
        shutil.copy(os.path.join(QOI, "source/RemoteFileService.js"),
                    os.path.join(approot, "source/"))
        shutil.copy(os.path.join(QOI, "source/FileStore.js"),
                    os.path.join(approot, "source/"))
        run_patch(approot, os.path.join(QOI, "patches/FolderContentsList.js.patch"))
        run_patch(approot, os.path.join(QOI, "patches/FolderContentsPane.js.patch"))
        shutil.copy(os.path.join(QOI, "assets/toolbar-icon-refresh.png"),
                    os.path.join(approot, "images/"))

    # Synergy Revival's photos-integration payload. Its app-side patches now live
    # in apps/com.palm.app.photos; the SERVICE patches below still come from here.
    PHI = os.path.join(DSDIR, "photos-integration")

    def edit_photos(approot):
        # The CE Photos (3.2.0) is a whole app tree, not a patch set: it lives in
        # apps/com.palm.app.photos and reaches the build through its feed ipk in
        # PatchOrReplace (scripts/photos-app.sh release). It carries the Synergy
        # cloud-source integration, the exhibition slideshow clock, the filename in
        # the single-photo toolbar, the hand-off to the CE Videos app (formerly
        # patches applied here) and rotate/crop. Swap it in for the stock tree; it stays a
        # staged PRELOAD like the Calendar, under the same bump_app_version() rule
        # (the staged ipk's filename, control Version and manifest.json stay
        # 3.0.8001; only appinfo says 3.2.0).
        #
        # The ipk also carries org.webosarchive.photos.service (the file writer behind
        # the photo editor) and the packageinfo.json that names it. The preload install
        # goes through com.palm.appinstaller, which registers a service from those two
        # -- the QuickOffice preload's layout -- so they ride in the staged ipk as well.
        ph = ipk_extract_data(IPK["photos"], os.path.join(tmp, "photos"))
        palm = os.path.join(ph, "usr/palm")
        src = os.path.join(palm, "applications/com.palm.app.photos")
        for need in ("applications/com.palm.app.photos/appinfo.json",
                     "applications/com.palm.app.photos/source/AlbumGridView.js",
                     "services/org.webosarchive.photos.service/services.json",
                     "packages/com.palm.app.photos/packageinfo.json"):
            if not os.path.exists(os.path.join(palm, need)):
                sys.exit(f"ERROR: {os.path.basename(IPK['photos'])}: payload has no "
                         f"usr/palm/{need}")
        shutil.rmtree(approot)
        shutil.copytree(src, approot, symlinks=True)
        staged_palm = os.path.dirname(os.path.dirname(approot))
        for sub in ("services/org.webosarchive.photos.service", "packages/com.palm.app.photos"):
            dst = os.path.join(staged_palm, sub)
            if os.path.exists(dst):
                sys.exit(f"ERROR: stock Photos staged ipk already has usr/palm/{sub}")
            shutil.copytree(os.path.join(palm, sub), dst, symlinks=True)
        # The preload pass (app-install, plain ipkg) installs the service's files
        # but never registers it on the bus; ce-register-cryptofs-services does.
        CE_CRYPTOFS_SERVICES.append(json.load(open(os.path.join(
            palm, "services/org.webosarchive.photos.service/services.json")))["id"])
        log(f"  app tree + photo-editor service from {os.path.basename(IPK['photos'])}")

    def edit_clock(approot):
        # The only CE change to the Clock ipk: its declared version. CE's clock
        # work is the Exhibition Time face (LunaSysMgr QML, tier 15c), which
        # ships outside this app — but this is the Clock the user sees listed,
        # so the version they see should follow the release.
        bump_app_version(approot, "3.0.1904", "3.1.1904")

    def edit_calendar(approot):
        # The CE Calendar (3.2.0) is a whole app tree, not a patch set: it lives
        # in apps/com.palm.app.calendar and reaches the build through its feed
        # ipk in PatchOrReplace. Swap it in for the stock tree.
        #
        # It stays a staged PRELOAD rather than becoming a rootfs app like the
        # Calculator: the Calendar carries db8 kinds/permissions and activities
        # under configuration/, which the stock preload install registers.
        # Baking it into the rootfs would mean re-homing all of those by hand.
        # Same rule as bump_app_version(): the staged ipk's filename, control
        # Version and manifest.json stay 3.0.11007; only appinfo says 3.2.0.
        cal = ipk_extract_data(IPK["calendar"], os.path.join(tmp, "calendar"))
        src = os.path.join(cal, "usr/palm/applications/com.palm.app.calendar")
        for need in ("appinfo.json", "index.html", "configuration/db/kinds/com.palm.calendar"):
            if not os.path.exists(os.path.join(src, need)):
                sys.exit(f"ERROR: {os.path.basename(IPK['calendar'])}: payload has no "
                         f"com.palm.app.calendar/{need}")
        shutil.rmtree(approot)
        shutil.copytree(src, approot, symlinks=True)
        log(f"  app tree replaced from {os.path.basename(IPK['calendar'])}")

    repack_staged_ipk("./usr/palm/ipkgs/com.quickoffice.webos_2.1.2113_ARM_release-arm.ipk",
                      "com.quickoffice.webos", edit_qo)
    repack_staged_ipk("./usr/palm/ipkgs/com.quickoffice.ar_10.3.484_ARM_release-arm.ipk",
                      "com.quickoffice.ar", edit_qo)
    repack_staged_ipk("./usr/palm/ipkgs/com.palm.app.photos/com.palm.app.photos_3.0.8001_all.ipk",
                      "com.palm.app.photos", edit_photos)
    repack_staged_ipk("./usr/palm/ipkgs/com.palm.app.clock/com.palm.app.clock_3.0.1904_all.ipk",
                      "com.palm.app.clock", edit_clock)
    repack_staged_ipk("./usr/palm/ipkgs/com.palm.app.calendar/com.palm.app.calendar_3.0.11007_all.ipk",
                      "com.palm.app.calendar", edit_calendar)

    # Photos SERVICE half (rootfs): dynamic PHOTO.UPLOAD source routing +
    # remote-first deletion. Utils.js's hunk 1 context has two whitespace-only
    # lines that don't byte-match stock (blank vs tab-indented) — apply with
    # -l --fuzz=3 and hard-verify both hunks' markers landed at the right spot.
    PSVC = "usr/palm/services/com.palm.service.photos/photos-src/base"
    psdir = os.path.join(tmp, "photos-svc")
    os.makedirs(os.path.join(psdir, "photos-src/base"))
    for fn in ("Utils.js", "Sync-Manager.js"):
        with open(os.path.join(psdir, "photos-src/base", fn), "wb") as f:
            f.write(sdata(f"./{PSVC}/{fn}"))
    run_patch(psdir, os.path.join(PHI, "patches/Sync-Manager.js.patch"))
    run_patch(psdir, os.path.join(PHI, "patches/Utils.js.patch"), args=("-l", "--fuzz=3"))
    ut = open(os.path.join(psdir, "photos-src/base/Utils.js")).read()
    if "Synergy-revival: ANY PHOTO.UPLOAD" not in ut or "doLocalRemoval" not in ut:
        sys.exit("ERROR: photos-service Utils.js patch markers missing after apply")
    for fn in ("Utils.js", "Sync-Manager.js"):
        wcopy(f"{PSVC}/{fn}", os.path.join(psdir, "photos-src/base", fn), 0o644)

    # 11) help-redirect : replay the postinst seds on the stock Help app source.
    # Base URL (drives tips/clips/featured/search) + device.do link + the
    # palm.com external-link domain check. No *-orig backups (re-Doctor to undo).
    log("tier: help-redirect (help.palm.com -> help.webosarchive.org)")
    um = sdata(HELP_SRC + "UrlManager.js").decode()
    um = sure_replace(um, "http://help.palm.com", "http://help.webosarchive.org",
                      "UrlManager.js base URL")
    w("usr/palm/applications/com.palm.app.help/help/source/UrlManager.js", um, 0o644)
    ha = sdata(HELP_SRC + "HelpApp.js").decode()
    ha = sure_replace(ha, "http://help.palm.com", "http://help.webosarchive.org",
                      "HelpApp.js device.do link")
    ha = sure_replace(ha, 'endsWith("palm.com")', 'endsWith("webosarchive.org")',
                      "HelpApp.js domain check")
    # The Care Pack page sells HP's warranty cover, which no longer exists. Its
    # entry in the contents is hidden until this check finds the Care Pack app
    # installed, remembered in the app's prefs, or listed in the App Catalog,
    # so without the check it never shows.
    ha = sure_replace(ha, "\t\tthis.$.carePackManager.checkAppAvailablility();\n",
                      "\t\t// webOS CE: no check for HP's Care Pack app, so its page is never offered\n",
                      "HelpApp.js Care Pack check", count=1)
    w("usr/palm/applications/com.palm.app.help/help/source/HelpApp.js", ha, 0o644)

    # 11b) Device Info : two CE changes to the stock com.palm.app.deviceinfo,
    # both applied to pristine stock source.
    #
    #   (a) The Build row. Tapping "Version" on the main scene toggles the row to
    #       "Build" and shows com.palm.properties.buildNumber -- BUILDNUMBER from
    #       /etc/palm-build-info, which CE deliberately leaves at the stock 86
    #       (the OTA fingerprint keys on it). CE's per-image counter is BUILDMARK,
    #       so that is the number worth showing. libluna-prefs serves
    #       com.palm.properties.<name> for every file in /etc/prefs/properties, so
    #       tier 19 drops the mark there as `buildMark` and the app prefers it,
    #       falling back to buildNumber on an image without one.
    #
    #   (b) An "About" item on the app menu, pushing a scene that carries the
    #       release's dedication to the community and the credits. New files
    #       (assistant, view, stylesheet, the moon) come from deviceinfo/about/
    #       in this repo; the names and the dedication text live in the assistant.
    log("tier: Device Info (BUILDMARK in the Build row + the CE About scene)")
    DIAPP = "usr/palm/applications/com.palm.app.deviceinfo"
    DISRC = os.path.join(HERE, "deviceinfo", "about")

    la = sdata(DEVINFO + "app/controllers/list-assistant.js").decode()

    # (a) ask for the mark alongside the build number ...
    la = sure_replace(
        la,
        '            key: "com.palm.properties.buildNumber"\n        }, {\n',
        '            key: "com.palm.properties.buildNumber"\n'
        '        }, {\n'
        '            key: "com.palm.properties.buildMark"\n'
        '        }, {\n',
        "deviceinfo list-assistant: buildMark property request", count=1)

    # ... and prefer it when it answers. The two Gets land in either order, so
    # each response is stashed and the displayed value recomputed; the field
    # keeps the name `buildNumber` because the Version/Build tap handler and the
    # updateFields filter both key on it.
    la = sure_replace(
        la,
        '\t\tif ("com.palm.properties.buildNumber" in payload)\n'
        '\t\t\tthis.fields.buildNumber = payload["com.palm.properties.buildNumber"].toUpperCase();\n',
        '\t\t// webOS CE: the Build row shows the CE BUILDMARK when the image has one\n'
        '\t\t// (/etc/prefs/properties/buildMark). CE leaves BUILDNUMBER at the stock\n'
        '\t\t// value -- the OTA fingerprint keys on it -- and bumps BUILDMARK once per\n'
        '\t\t// bake, so the mark is what identifies a CE image. Stock is the fallback.\n'
        '\t\tif ("com.palm.properties.buildNumber" in payload)\n'
        '\t\t\tthis.stockBuildNumber = payload["com.palm.properties.buildNumber"].toUpperCase();\n'
        '\t\t\n'
        '\t\tif ("com.palm.properties.buildMark" in payload)\n'
        '\t\t\tthis.buildMark = payload["com.palm.properties.buildMark"].toUpperCase();\n'
        '\t\t\n'
        '\t\tif (this.buildMark || this.stockBuildNumber)\n'
        '\t\t\tthis.fields.buildNumber = this.buildMark || this.stockBuildNumber;\n',
        "deviceinfo list-assistant: Build row sourced from buildMark", count=1)

    # (b) the About item: command, menu entry, menu model, and the push handler
    la = sure_replace(
        la,
        "\t\t  runHiddenApp: {command:'cmdHiddenApp', target: this.pushHiddenApp.bind(this)} \n",
        "\t\t  runHiddenApp: {command:'cmdHiddenApp', target: this.pushHiddenApp.bind(this)},\n"
        "\t\t  loadAbout: {command:'cmdAbout', target: this.pushAbout.bind(this)} \n",
        "deviceinfo list-assistant: About command", count=1)
    la = sure_replace(
        la,
        "\t\tvar hiddenAppItem = {label: $L('Custom Application...'), "
        "command:this.COMMAND_MENU.runHiddenApp.command, checkEnabled:true};\n",
        "\t\tvar hiddenAppItem = {label: $L('Custom Application...'), "
        "command:this.COMMAND_MENU.runHiddenApp.command, checkEnabled:true};\n"
        "\t\tvar aboutItem = {label: $L('About'), "
        "command:this.COMMAND_MENU.loadAbout.command, checkEnabled:true};\n",
        "deviceinfo list-assistant: About menu item", count=1)
    la = sure_replace(
        la,
        "            items: [defaultAppItem, certMgrItem, diagnosticItem, "
        "hiddenAppItem, Mojo.Menu.helpItem]\n",
        "            items: [defaultAppItem, certMgrItem, diagnosticItem, "
        "hiddenAppItem, aboutItem, Mojo.Menu.helpItem]\n",
        "deviceinfo list-assistant: About in the app menu model", count=1)
    la = sure_replace(
        la,
        '\tpushHiddenApp: function() {\n'
        '\t\tthis.controller.stageController.pushScene("customapp");\n'
        '\t},\n',
        '\tpushHiddenApp: function() {\n'
        '\t\tthis.controller.stageController.pushScene("customapp");\n'
        '\t},\n'
        '\n'
        '\tpushAbout: function() {\n'
        '\t\tthis.controller.stageController.pushScene("about");\n'
        '\t},\n',
        "deviceinfo list-assistant: pushAbout", count=1)
    w(f"{DIAPP}/app/controllers/list-assistant.js", la, 0o644)

    # 11b-2) CE OTA trust anchor: the signing public key + its verifier.
    #
    # This is the ONLY OTA component in the image, and it is here because it is
    # the only one that cannot be added later. A trust root delivered over an
    # untrusted channel is not a trust root: if the key shipped in a future
    # update, that update would itself be unauthenticated. Everything else --
    # the daemon, the bridge service, the patched Updates UI -- can arrive via
    # Preware afterwards and be authenticated BY this key.
    # (OTA project: OTA-IMAGE-INTEGRATION.md rev2 §1 + §11 option A;
    #  signing design: OTA-3.1.0.md Part II and keys/README.md there.)
    #
    # The verifier deliberately uses the STOCK /usr/bin/openssl (0.9.8k, 2009),
    # which this image does not replace -- the TLS tier adds /usr/lib/ssl11 and
    # wraps curl, but leaves openssl alone. So the same script verifies on
    # stock 3.0.5 and on CE 3.1.0: a device does not need the modern crypto it
    # might be trying to install in order to check the signature on it.
    log("tier: CE OTA trust anchor (signing key + verifier)")
    OTA_SRC = os.path.join(HERE, "ce-ota")
    OTA_KEY_FPR = ("3f02d369e69d86e3616f85f04b42db6dc7383817fc48078987"
                   "7216f2e3f9fa79")
    ota_key = os.path.join(OTA_SRC, "ce-ota-signing.pub")
    # Assert the key we are about to freeze into a GA image is the intended one.
    # Fingerprint is over the DER SubjectPublicKeyInfo, not the PEM bytes, so it
    # is stable across re-encoding. A wrong or truncated key fails the build.
    der = subprocess.run(["openssl", "rsa", "-pubin", "-in", ota_key,
                          "-outform", "DER"], capture_output=True)
    if der.returncode != 0:
        sys.exit("ERROR: CE OTA key is not a readable public key: "
                 + der.stderr.decode()[:200])
    got = hashlib.sha256(der.stdout).hexdigest()
    if got != OTA_KEY_FPR:
        sys.exit(f"ERROR: CE OTA signing key fingerprint mismatch\n"
                 f"  expected {OTA_KEY_FPR}\n  got      {got}\n"
                 f"  refusing to bake an unexpected trust anchor")
    wcopy("usr/share/ce-ota/keys/ce-ota-signing.pub", ota_key, 0o644)
    wcopy("usr/bin/ce-ota-verify", os.path.join(OTA_SRC, "ce-ota-verify"), 0o755)

    # ce-ota-finish: what an OTA cannot do from the update ramdisk (cryptofs
    # apps and seed, the NVRAM boot logo, leftovers of feed installs). A real
    # script file, not a job literal: build/full-ce/ce-ota/ce-ota-finish.sh.
    # It works out what changed on the device from this image and the lists
    # of the images a device can have come from (make-payload.py finish-list),
    # and on a flashed device it flags itself done on the first boot.
    # Docs/OTA-PLAN.md section 2.2.
    wcopy("usr/share/ce-ota/ce-ota-finish.sh",
          os.path.join(OTA_SRC, "ce-ota-finish.sh"), 0o755)
    ota_lists = sorted(n for n in os.listdir(os.path.join(OTA_SRC, "finish"))
                       if n.startswith("from-") and n.endswith(".list"))
    if not ota_lists:
        sys.exit("ERROR: no build/full-ce/ce-ota/finish/from-*.list for ce-ota-finish")
    for n in ota_lists:
        wcopy("usr/share/ce-ota/finish/" + n, os.path.join(OTA_SRC, "finish", n), 0o644)
    # HP's data migrations do not run on an update to this image.
    #
    # The update ramdisk ends with post-update -> datamigration_ota, which starts
    # the bus and db8 inside the NEW rootfs and runs com.palm.service.migration.
    # That service runs each script named in resources/migration.json once per
    # device (it keeps a record in db8). A Doctor-flashed device has never run
    # any of them, so its first OTA would run all eleven against the owner's
    # data: 004 re-parses and merges every contact that has an address, 005
    # calls fixup() and save() on every person, 011 recomputes every person's
    # sort key, 013 deletes Skype accounts. HP wrote them for data made by
    # older releases; a device flashed with 3.0.5 or CE made its data in the
    # current form, and a device HP updated ran them then. Nobody has run them
    # over CE's contacts (the community app, Import vCards), and the place to
    # find out is not an owner's TouchPad in the update ramdisk.
    #
    # So the list of migrations is removed. What the service does besides is
    # kept: the "imports" entry (webOS 1.x data, never present here) and, in
    # handlers/migrate.js, the configurator run that reloads db kinds and file
    # cache types after an update. A flash is not affected: it never ran them.
    # This file is also where a CE data migration would go, should one be needed.
    MIG = "./usr/palm/services/com.palm.service.migration/resources/migration.json"
    mig = json.loads(read_rootfs(ROOTFS_TGZ, exact=[MIG])[MIG]["data"].decode("utf-8"))
    dropped = [m["path"] for m in mig.pop("migrations", [])]
    if len(dropped) != 11 or "imports" not in mig:
        sys.exit(f"ERROR: migration.json is not the stock one (migrations: {len(dropped)})")
    w(MIG[2:], (json.dumps(mig, indent=4) + "\n").encode("utf-8"), 0o644)
    log(f"  migration.json: {len(dropped)} HP data migrations will not run on an update")

    # migrate.js must never strand a device for what an owner installed.
    #
    # 2026-11-24, a daily driver on 600070 -> 600120: the payload installed, then
    # post-update's last step stranded it ("!" www.palm.com/ROM, no retry). The
    # first configurator run in performDataMigration got "Partial configuration
    # - 4 ok, 3 failed": three C+DAV kinds that the configurator refuses at every
    # normal boot too, where it is one log line. Any homebrew file in
    # /etc/palm/db/{kinds,permissions}, /etc/palm/activities or a filecache type
    # dir can do the same, and such packages keep the OS going (C+DAV, WebCal
    # Sync, shared with LuneOS), so the update supports them.
    #
    # Foundations' Future.onError makes failCallback (process.exit(1)) the error
    # handler of every later then(), so HP's "catch the configurator exception
    # and keep going" after the second run is dead code: an exception at any
    # step exits, datamigration sees no returnValue:true, post-update fails and
    # ota.sh bricks. Three changes:
    #   - runConfigurator never fails: it logs what was refused and succeeds.
    #     The configurator runs at every boot and its cache was just wiped, so
    #     whatever loads at all loads at the next boot, as it did before.
    #   - failCallback logs and continues with the next step instead of exiting
    #     (it reads the exception, so setting a result resumes the chain).
    #   - TEST_MODE: a failing import or migration script is logged and not
    #     recorded, so it runs again next time, instead of bricking.
    # The data is already on disk: nothing in this service can make a device
    # worse off than "!" would.
    MJS = "./usr/palm/services/com.palm.service.migration/handlers/migrate.js"
    mjs = read_rootfs(ROOTFS_TGZ, exact=[MJS])[MJS]["data"].decode("utf-8")
    MJS_EDITS = [
        ("var TEST_MODE = false;",
         "var TEST_MODE = true; // webOS CE: a failing script never strands an update"),
        ("\tlogger.log(\"DATA MIGRATION FAILURE CALLBACK: got exception: \" + JSON.stringify(future.exception));\n"
         "\tprocess.exit(1);\n",
         "\tlogger.log(\"DATA MIGRATION FAILURE CALLBACK: got exception: \" + JSON.stringify(future.exception));\n"
         "\t// webOS CE: log and go on with the next step; exiting here strands the device\n"
         "\tlogger.error(\"CE: continuing the migration past this error\");\n"
         "\tfuture.result = { ceContinued: true };\n"),
        ("function runConfigurator(types) {\n"
         "    return palmcall(\"com.palm.configurator\", \"run\", { types: types });\n"
         "}\n",
         "function runConfigurator(types) {\n"
         "    // webOS CE: a configuration the configurator refuses (an owner's homebrew\n"
         "    // kind, permission, activity) is logged, never fatal: it is only a log\n"
         "    // line at every normal boot too.\n"
         "    var future = palmcall(\"com.palm.configurator\", \"run\", { types: types });\n"
         "    future.then(function(f) {\n"
         "        try {\n"
         "            f.result = f.result;\n"
         "        } catch (e) {\n"
         "            logger.error(\"CE: configurator \" + JSON.stringify(types) + \" did not fully succeed, continuing: \" + JSON.stringify(e));\n"
         "            f.result = { returnValue: false, ceTolerated: true };\n"
         "        }\n"
         "    });\n"
         "    return future;\n"
         "}\n"),
    ]
    for old, new in MJS_EDITS:
        if mjs.count(old) != 1:
            sys.exit(f"ERROR: migrate.js is not the stock one (missing: {old.splitlines()[0]!r})")
        mjs = mjs.replace(old, new)
    w(MJS[2:], mjs.encode("utf-8"), 0o644)
    log("  migrate.js: configurator refusals and script errors are logged, never fatal")

    # datamigration_ota (the new rootfs's, run by post-update in a chroot) is the
    # last step of the update ramdisk, and its exit status alone decides between
    # booting the new system and stranding the device: post-update returns it and
    # ota.sh bricks on any failure. By this point the payload is installed and
    # the partitions are back. With no data migrations left (above), what the
    # service still does is redone at every boot, so a failure here is logged
    # and the update boots. It also waited forever for each ls-hubd: a hub that
    # dies on an owner's role or service file would leave the device in the
    # ramdisk until its battery ran out. Each wait is now bounded.
    DMO = "./usr/bin/datamigration_ota"
    dmo = read_rootfs(ROOTFS_TGZ, exact=[DMO])[DMO]["data"].decode("utf-8")
    DMO_EDITS = [
        ("while [ ! -e /tmp/privateDone ]; do\n  sleep 1\ndone\n",
         "# webOS CE: bounded, so a hub that never comes up cannot hold the device here\n"
         "_w=0\n"
         "while [ ! -e /tmp/privateDone ] && [ $_w -lt 120 ]; do\n  sleep 1; _w=`expr $_w + 1`\ndone\n"
         "[ -e /tmp/privateDone ] || echo \"webOS CE: the private bus did not come up in 120 s, going on\"\n"),
        ("while [ ! -e /tmp/publicDone ]; do\n  sleep 1\ndone\n",
         "_w=0\n"
         "while [ ! -e /tmp/publicDone ] && [ $_w -lt 120 ]; do\n  sleep 1; _w=`expr $_w + 1`\ndone\n"
         "[ -e /tmp/publicDone ] || echo \"webOS CE: the public bus did not come up in 120 s, going on\"\n"),
        ("exec /usr/bin/datamigration progressOn\n",
         "# webOS CE: the update is installed; a migration that does not report\n"
         "# success is logged and the new system boots (the configurator reloads every\n"
         "# kind at every boot). A nonzero exit here strands the device at \"!\".\n"
         "/usr/bin/datamigration progressOn\n"
         "_rc=$?\n"
         "echo \"datamigration returned $_rc\"\n"
         "[ $_rc -eq 0 ] || echo \"webOS CE: the migration did not report success; booting the update anyway\"\n"
         "exit 0\n"),
    ]
    for old, new in DMO_EDITS:
        if dmo.count(old) != 1:
            sys.exit(f"ERROR: datamigration_ota is not the stock one (missing: {old.splitlines()[0]!r})")
        dmo = dmo.replace(old, new)
    w(DMO[2:], dmo.encode("utf-8"), 0o755)
    log("  datamigration_ota: bounded bus waits; a failed migration no longer strands an update")

    # ce-preload-versions: Calendar and Photos are staged under their stock
    # version numbers, so ipkg records those and Preware offers its feed's
    # 3.2.0 as an update to an app the device already has. The script records
    # each staged preload under the version its own appinfo.json declares. See
    # its header. At first use it waits for the preload pass to finish.
    wcopy("usr/palm/ce-seed/ce-preload-versions.sh",
          os.path.join(OTA_SRC, "ce-preload-versions.sh"), 0o755)
    w("etc/event.d/ce-preload-versions",
      "# ce-preload-versions -- webOS CE: record staged preloads (Calendar, Photos)\n"
      "# under the version they really are, so Preware does not offer the feed's\n"
      "# copy of the same app as an update. No flag: one cheap pass at every boot.\n"
      "\n"
      "start on stopped finish\n"
      "start on first-use-finished\n"
      "\n"
      "console none\n"
      "\n"
      "script\n"
      "    [ -f /var/luna/preferences/ran-first-use ] || [ \"$UPSTART_EVENT\" = first-use-finished ] || exit 0\n"
      "    if [ \"$UPSTART_EVENT\" = first-use-finished ]; then\n"
      "        exec sh /usr/palm/ce-seed/ce-preload-versions.sh wait\n"
      "    fi\n"
      "    sleep 90\n"
      "    exec sh /usr/palm/ce-seed/ce-preload-versions.sh\n"
      "end script\n", 0o644)
    log("  ce-preload-versions job installed")

    w("etc/event.d/ce-ota-finish",
      "# ce-ota-finish -- webOS CE: finish an update on the first boot of the new\n"
      "# image: the cryptofs apps and seed files an OTA payload cannot reach, and\n"
      "# the boot logo in NVRAM. Exits at once when there is nothing to do, and\n"
      "# on a flashed device flags itself done before first use.\n"
      "\n"
      "start on stopped finish\n"
      "\n"
      "console none\n"
      "\n"
      "script\n"
      "    exec sh /usr/share/ce-ota/ce-ota-finish.sh\n"
      "end script\n", 0o644)
    log(f"  ce-ota-finish job installed ({len(ota_lists)} origin list(s): "
        + ", ".join(n[5:-5] for n in ota_lists) + ")")
    log(f"  key fingerprint (DER SPKI sha256) verified: {got[:16]}…")

    # 11c) Device Info: "HP webOS Account" -> "webOS Account".
    #
    # The heading over the account row, and the same phrase in the full-erase
    # confirmation. There is no HP account any more -- CE's first-use creates a
    # webOS Archive community account -- so the label names a thing that does
    # not exist.
    #
    # Localization here is per-locale HTML overrides, not a string table, so the
    # phrase is duplicated across every language and each wraps it differently:
    #   en  HP webOS Account      de  HP webOS-Konto
    #   fr  Compte HP webOS       es  Cuenta de HP webOS
    #   it  Account HP webOS
    # All of them contain the literal "HP webOS", so dropping the vendor word is
    # one rule that reads correctly in every language.
    #
    # DELIBERATELY NOT the app's other "HP webOS" strings: customapp-assistant.js
    # and the strings.json tables carry the retail "HP webOS demo" text, which is
    # a different feature -- and those tables are keyed BY the English string, so
    # rewriting a key there would break the lookup and fall back to English.
    log('tier: Device Info account label ("HP webOS Account" -> "webOS Account")')
    # `stock` carries only the members other tiers asked for, so read the app's
    # own tree here rather than widening that list for one label.
    di_stock = read_rootfs(ROOTFS_TGZ, prefixes=[DEVINFO])
    di_views = sorted(n for n in di_stock
                      if n.endswith("/views/list/list-scene.html")
                      or n.endswith("/views/erase/fullerase-dialog.html"))
    di_done = []
    for name in di_views:
        body = di_stock[name]["data"].decode("utf-8")
        if "HP webOS" not in body:
            continue          # de's erase dialog already says "webOS-Kontos"
        w(name[2:], body.replace("HP webOS", "webOS").encode("utf-8"), 0o644)
        di_done.append(name.split("com.palm.app.deviceinfo/")[1])
    if len(di_done) < 10:
        sys.exit(f"ERROR: deviceinfo account label: expected the phrase in ~12 "
                 f"view files, patched {len(di_done)}: {di_done}")
    log(f"  account label de-branded in {len(di_done)} view file(s)")

    # register the new scene with Mojo, and link its stylesheet
    sj = sdata(DEVINFO + "sources.json").decode()
    sj = sure_replace(
        sj,
        '    "source": "app\\/controllers\\/customapp-assistant.js",\n'
        '    "scenes": "customapp"    \n'
        '}]',
        '    "source": "app\\/controllers\\/customapp-assistant.js",\n'
        '    "scenes": "customapp"    \n'
        '}, {\n'
        '    "source": "app\\/controllers\\/about-assistant.js",\n'
        '    "scenes": "about"    \n'
        '}]',
        "deviceinfo sources.json: about scene", count=1)
    w(f"{DIAPP}/sources.json", sj, 0o644)

    ix = sdata(DEVINFO + "index.html").decode()
    ix = sure_replace(
        ix,
        '\t<link href="stylesheets/overrides.css" media="screen" rel="stylesheet" type="text/css" />\n',
        '\t<link href="stylesheets/overrides.css" media="screen" rel="stylesheet" type="text/css" />\n'
        '\t<link href="stylesheets/ce-about.css" media="screen" rel="stylesheet" type="text/css" />\n',
        "deviceinfo index.html: ce-about.css link", count=1)
    w(f"{DIAPP}/index.html", ix, 0o644)

    # The credits list must be real before an image ships with it.
    about_js = open(os.path.join(DISRC, "about-assistant.js")).read()
    if "CE_CREDITS_PLACEHOLDER" in about_js:
        sys.exit("ERROR: build/full-ce/deviceinfo/about/about-assistant.js still "
                 "carries the CE_CREDITS placeholder — fill in the real credits "
                 "before baking an image.")
    wcopy(f"{DIAPP}/app/controllers/about-assistant.js",
          os.path.join(DISRC, "about-assistant.js"), 0o644)
    wcopy(f"{DIAPP}/app/views/about/about-scene.html",
          os.path.join(DISRC, "about-scene.html"), 0o644)
    wcopy(f"{DIAPP}/stylesheets/ce-about.css",
          os.path.join(DISRC, "ce-about.css"), 0o644)
    wcopy(f"{DIAPP}/images/ce-about-moon.png",
          os.path.join(DISRC, "ce-about-moon.png"), 0o644)

    # 11d) CE's system files from system/: the account templates (profile
    # account named "webOS Account", Facebook without its dead CALENDAR and
    # CONTACTS providers, LinkedIn hidden), the accounts library's "Get
    # started with your webOS account:" string, and the contacts framework's
    # AppPrefs fix (one prefs record, not two; duplicates healed). system/ holds them as finished
    # files at their device paths -- the copies other projects (Lunacy) take --
    # so the image takes them from there too; account_templates.py is what made
    # them, and its docstring has the reasons. system/README.md maps the files.
    #
    # Each tree must cover exactly the files of what it replaces (the stock
    # template dir; the accounts library tier 10 replayed from enyo-accounts),
    # so a changed upstream fails here instead of shipping a mix.
    SYSTEM = os.path.join(PROJ, "system")
    log("tier: CE system files (account templates, accounts library) from system/")

    def system_files(rel):
        root = os.path.join(SYSTEM, rel)
        out = set()
        for dp, _, fns in os.walk(root):
            for fn in fns:
                out.add(os.path.relpath(os.path.join(dp, fn), root))
        if not out:
            sys.exit(f"ERROR: system/{rel} is missing or empty")
        return out

    sys_done = 0
    for tdir in ("com.palm.palmprofile", "com.palm.facebook", "com.palm.linkedin"):
        rel = f"usr/palm/public/accounts/{tdir}"
        ours = system_files(rel)
        stock_t = {n[len(f"./{rel}/"):] for n in stock_names if n.startswith(f"./{rel}/")}
        if ours != stock_t:
            sys.exit(f"ERROR: system/{rel} does not match the stock template's files: "
                     f"only in system/ {sorted(ours - stock_t)}, only in stock {sorted(stock_t - ours)}")
        for f in sorted(ours):
            if f.endswith(".json"):
                wcopy(f"{rel}/{f}", os.path.join(SYSTEM, rel, f), 0o644)
                sys_done += 1
    if sys_done != 24:
        sys.exit(f"ERROR: account templates: expected 24 template JSON files "
                 f"(8 each: palmprofile, facebook, linkedin), copied {sys_done}")

    rel = "usr/palm/frameworks/enyo/0.10/framework/lib/accounts"
    ours = system_files(rel)
    replayed = set()
    for dp, _, fns in os.walk(os.path.join(OUT_ROOT, rel)):
        for fn in fns:
            replayed.add(os.path.relpath(os.path.join(dp, fn), os.path.join(OUT_ROOT, rel)))
    if ours != replayed:
        sys.exit(f"ERROR: system/{rel} does not match the enyo-accounts replay: "
                 f"only in system/ {sorted(ours - replayed)}, only in the replay {sorted(replayed - ours)}")
    lib_done = []
    for f in sorted(ours):
        mine = open(os.path.join(SYSTEM, rel, f), "rb").read()
        if mine != open(os.path.join(OUT_ROOT, rel, f), "rb").read():
            w(f"{rel}/{f}", mine, 0o644)
            lib_done.append(f)
    lib_icons = ["images/appcatalog-32x32.png", "images/appcatalog-48x48.png"]
    # what CE changed in the library: its string tables and the phrases
    # util.js looks up in them (hp_wording.py), the two catalog icons, and
    # add-account.js (a template's own loc_subtitle, for Microsoft Outlook)
    lib_strings = [f for f in lib_done if f not in lib_icons]
    lib_want = sorted(f"resources/{n}.json" for n in
                      ("de", "en", "en_ca", "es", "es_es", "fr", "fr_ca", "it")) + [
                          "source/add-account.js", "source/credentials.js", "source/util.js"]
    if lib_strings != lib_want or not all(f in lib_done for f in lib_icons):
        sys.exit(f"ERROR: accounts library: expected system/ to differ from the "
                 f"enyo-accounts replay in {lib_want} and the two icons, found {lib_done}")

    # The stock contacts framework (no community build replaces it): its
    # AppPrefs lives in FOUR copies -- the source file, concatenated.js (what
    # MojoLoader evaluates when no builtin exists), the minified 114contacts.js
    # that com.palm.service.contacts loads under node, and the prebuilt Mojo
    # builtin mojo/builtins/palmcontactsVersion1_0.js, which is what LunaSysMgr
    # actually gives apps (patching only the first three changed nothing on
    # the device). Only those four may differ from stock.
    rel = "usr/palm/frameworks/contacts"
    stock_fw = {n[len(f"./{rel}/"):]: e for n, e in
                read_rootfs(ROOTFS_TGZ, prefixes=[f"./{rel}/"]).items()
                if e["type"] == "file"}
    ours = {f for f in system_files(rel)
            if not os.path.islink(os.path.join(SYSTEM, rel, f))}
    if ours != set(stock_fw):
        sys.exit(f"ERROR: system/{rel} does not match the stock framework's files: "
                 f"only in system/ {sorted(ours - set(stock_fw))}, "
                 f"only in stock {sorted(set(stock_fw) - ours)}")
    fw_done = []
    for f in sorted(ours):
        mine = open(os.path.join(SYSTEM, rel, f), "rb").read()
        if mine != stock_fw[f]["data"]:
            w(f"{rel}/{f}", mine, 0o755 if os.access(os.path.join(SYSTEM, rel, f), os.X_OK) else 0o644)
            fw_done.append(f)
    if fw_done != ["submission/114/concatenated.js", "submission/114/javascript/AppPrefs.js",
                   "submission/114contacts.js"]:
        sys.exit(f"ERROR: contacts framework: expected system/ to differ from stock "
                 f"in AppPrefs' three copies only, got {fw_done}")
    rel = "usr/palm/frameworks/mojo/builtins/palmcontactsVersion1_0.js"
    if os.listdir(os.path.join(SYSTEM, "usr/palm/frameworks/mojo/builtins")) != ["palmcontactsVersion1_0.js"]:
        sys.exit("ERROR: system/usr/palm/frameworks/mojo/builtins should hold only palmcontactsVersion1_0.js")
    mine = open(os.path.join(SYSTEM, rel), "rb").read()
    if mine == read_rootfs(ROOTFS_TGZ, exact=[f"./{rel}"])[f"./{rel}"]["data"]:
        sys.exit(f"ERROR: system/{rel} is identical to stock; the AppPrefs fix is missing")
    w(rel, mine, 0o644)

    # 11e) App Catalog icons: the old HP shopping bag -> the webOS App Catalog
    # artwork (the community catalog's own icon, so the "Find more..." rows in
    # Exhibition, Search and the accounts lists match the app they open).
    # Stock has no shared asset -- each app and framework ships its own copy,
    # and the 24px notification glyph is a hand-made colour version --
    # so every copy is a finished file in system/ at its device path. The
    # accounts library's two copies ride tier 11d's tree above; findapps-icon.png
    # is lifted from the catalog ipk in tier 8.
    CATALOG_ICONS = (
        "usr/palm/applications/com.palm.app.exhibitionpreferences/images/appcatalog.png",
        "usr/palm/applications/com.palm.app.searchpreferences/images/appcatalog.png",
        "usr/palm/frameworks/accounts.ui/submission/41/images/appcatalog-32x32.png",
        "usr/palm/frameworks/accounts.ui/submission/41/images/1.5/appcatalog-32x32.png",
        "usr/lib/luna/system/luna-systemui/images/notification-large-appcatalog.png",
        "usr/lib/luna/system/luna-systemui/images/notification-small-appcatalog.png",
        "usr/palm/applications/com.palm.app.swmanager/images/appcatalog_icon.png",
        "usr/palm/services/com.palm.service.appcatalog/icon.png",
        "usr/palm/ipkgs/payment/icon.png",
    )
    log("tier: App Catalog icons (HP bag -> webOS App Catalog) from system/")
    stock_icons = read_rootfs(ROOTFS_TGZ, exact=[f"./{r}" for r in CATALOG_ICONS])
    for rel in CATALOG_ICONS:
        if f"./{rel}" not in stock_icons:
            sys.exit(f"ERROR: App Catalog icon /{rel} is not in the stock rootfs; "
                     f"stock moved it, so find the new path before shipping the old bag")
        mine = open(os.path.join(SYSTEM, rel), "rb").read()
        if mine == stock_icons[f"./{rel}"]["data"]:
            sys.exit(f"ERROR: system/{rel} is still the stock HP bag")
        w(rel, mine, 0o644)

    # 11f) Boot logo: the HP badge -> CE's moon, in the three places it lives.
    # tools/boot-logo/build-boot-logo.py makes all three from one pair of
    # images; its docstring has the sizes and the reason for the rotation.
    #
    #   - LunaSysMgr's pair, hp-logo.png and hp-logo-bright.png: the second is
    #     faded in and out over the first to pulse while the system starts.
    #     The names are compiled in, so only the contents change.
    #   - bootie's logo, drawn from the NVRAM section logo-boot before the
    #     kernel is up. The Doctor fills that section from webOS.tar's
    #     BootLogo.tga (topaz.xml), which is not in the rootfs: the copy goes
    #     to the overlay's webos/ folder and the harness swaps the member.
    #   - /boot/boot-images.tar.gz, which the bootie-images postinst hands to
    #     trenchcoat to rewrite the same NVRAM sections on a running device.
    #     Same logo there, so that path does not put the badge back.
    #
    # The other nine NVRAM images (charging, no battery, ...) stay stock.
    log("tier: boot logo (HP badge -> the moon) from system/")
    LOGO_PNGS = ("usr/palm/sysmgr/images/hp-logo.png",
                 "usr/palm/sysmgr/images/hp-logo-bright.png")
    BOOT_IMAGES = "boot/boot-images.tar.gz"
    stock_logo = read_rootfs(ROOTFS_TGZ, exact=[f"./{r}" for r in LOGO_PNGS + (BOOT_IMAGES,)])
    for rel in LOGO_PNGS:
        mine = open(os.path.join(SYSTEM, rel), "rb").read()
        if mine == stock_logo[f"./{rel}"]["data"]:
            sys.exit(f"ERROR: system/{rel} is still the stock HP badge")
        # IHDR: both must be the canvas LunaSysMgr centres, 8-bit RGB, no alpha
        if mine[:8] != b"\x89PNG\r\n\x1a\n" or mine[16:26] != (
                b"\x00\x00\x00\xc8\x00\x00\x00\xc8\x08\x02"):
            sys.exit(f"ERROR: system/{rel} is not a 200x200 8-bit RGB PNG")
        w(rel, mine, 0o644)

    stock_tga_path = os.path.join(WORK, "webos", "BootLogo.tga")
    stock_tga = open(stock_tga_path, "rb").read()
    new_tga = open(os.path.join(SYSTEM, "boot/boot-images/BootLogo.tga"), "rb").read()
    if new_tga == stock_tga:
        sys.exit("ERROR: system/boot/boot-images/BootLogo.tga is still the stock HP badge")
    # bootie's TGA parser has only been tried with stock's encoding: same
    # 18-byte header (RLE true-colour, 200x200, 32-bit, bottom-left origin).
    if new_tga[:18] != stock_tga[:18]:
        sys.exit(f"ERROR: BootLogo.tga header {new_tga[:18].hex()} differs from stock's "
                 f"{stock_tga[:18].hex()}; rebuild it with tools/boot-logo/build-boot-logo.py")
    # the NVRAM image region is 4MB less env (16KB) and tokens (4KB), shared by ten logos
    if len(new_tga) > 128 * 1024:
        sys.exit(f"ERROR: BootLogo.tga is {len(new_tga)} bytes; stock is {len(stock_tga)}")
    src_tar = gzip.decompress(stock_logo[f"./{BOOT_IMAGES}"]["data"])
    out_tar = io.BytesIO()
    swapped = 0
    with tarfile.open(fileobj=io.BytesIO(src_tar)) as tin, \
            tarfile.open(fileobj=out_tar, mode="w", format=tarfile.GNU_FORMAT) as tout:
        for m in tin:
            data = tin.extractfile(m).read() if m.isfile() else None
            if os.path.basename(m.name) == "BootLogo.tga":
                if data != stock_tga:
                    sys.exit("ERROR: boot-images.tar.gz's BootLogo.tga is not webOS.tar's; "
                             "stock changed, look before replacing it")
                data = new_tga
                m.size = len(data)
                swapped += 1
            tout.addfile(m, io.BytesIO(data) if data is not None else None)
    if swapped != 1:
        sys.exit(f"ERROR: boot-images.tar.gz: expected one BootLogo.tga, found {swapped}")
    gz = io.BytesIO()
    with gzip.GzipFile(fileobj=gz, mode="wb", mtime=0) as g:
        g.write(out_tar.getvalue())
    w(BOOT_IMAGES, gz.getvalue(), 0o644)
    # webOS.tar member override, beside rootfs/ (harness.py: load_webos_overrides)
    os.makedirs(os.path.join(OUT, "webos"), exist_ok=True)
    with open(os.path.join(OUT, "webos", "BootLogo.tga"), "wb") as f:
        f.write(new_tga)
    log(f"  webos   BootLogo.tga ({len(new_tga)} bytes, replaces the webOS.tar member)")

    # AT&T: the Doctor skips the modem. installer.xml maps a firmware tar per
    # modem type; with every mapping empty, ModemUpdateStage logs "Unable to get
    # firmware for modem type ..." and finishes, the path HP's own AT&T Doctor
    # already takes on an ERICSSON unit (ATT-VARIANT.md section 4). The 30 MB
    # firmware tar becomes a 0-byte placeholder, as in the Wi-Fi JAR. Nothing on
    # the device changes: att.tar's topazumtsfw-att ipk is passed through.
    if VARIANT == "att":
        stock_ix = open(os.path.join(WORK, "webos", "installer.xml"), encoding="utf-8").read()
        modem_line = ('<ModemUpdater cdma="" umts="topazumtsfw.tar" world="topazumtsfw-row.tar"'
                      '  ericsson="" sierra="" att=""/>')
        if stock_ix.count(modem_line) != 1:
            sys.exit("ERROR: webOS.tar installer.xml's ModemUpdater line is not stock's; "
                     "look before skipping the modem")
        new_ix = stock_ix.replace(modem_line, '<ModemUpdater cdma="" umts="" world=""'
                                  '  ericsson="" sierra="" att=""/>')
        with open(os.path.join(OUT, "webos", "installer.xml"), "w", encoding="utf-8") as f:
            f.write(new_ix)
        open(os.path.join(OUT, "webos", "topazumtsfw.tar"), "wb").close()
        log("  webos   installer.xml (no modem firmware mapped: the Doctor skips the modem)")
        log("  webos   topazumtsfw.tar (0 bytes, as in the Wi-Fi JAR)")

    # USB connection: a banner and the dashboard instead of the stock popup.
    rel = "usr/lib/luna/system/luna-systemui/data/StoragedService.js"
    if f"./{rel}" not in stock_names:
        sys.exit(f"ERROR: {rel} is not in the stock image")
    wcopy(rel, os.path.join(SYSTEM, rel), 0o644)

    # Non-HP charger: a "Third Party Charger Detected" banner instead of the
    # persistent "Device May Not Charge" popup.
    rel = "usr/lib/luna/system/luna-systemui/data/PowerdService.js"
    if f"./{rel}" not in stock_names:
        sys.exit(f"ERROR: {rel} is not in the stock image")
    wcopy(rel, os.path.join(SYSTEM, rel), 0o644)

    # Calendar framework: repeat expansion rewritten around wall-clock times,
    # and southern daylight time (tools/calendar-sweep tests it). Every copy a
    # loader can reach: source, the app's concatenated.js, the services' minified.
    for rel in ("usr/palm/frameworks/calendar/submission/42/javascript/event-manager.js",
                "usr/palm/frameworks/calendar/submission/42/javascript/timezone-manager.js",
                "usr/palm/frameworks/calendar/submission/42/javascript/rrule-manager.js",
                "usr/palm/frameworks/calendar/submission/42/concatenated.js",
                "usr/palm/frameworks/calendar/submission/42calendar.js"):
        if f"./{rel}" not in stock_names:
            sys.exit(f"ERROR: {rel} is not in the stock image")
        mine = open(os.path.join(SYSTEM, rel), "rb").read()
        if mine == read_rootfs(ROOTFS_TGZ, exact=[f"./{rel}"])[f"./{rel}"]["data"]:
            sys.exit(f"ERROR: system/{rel} is identical to stock; the repeat fixes are missing")
        w(rel, mine, 0o644)

    # Time zones: stock is 2011 data. The compiled tree is from
    # tools/tzdata/build-zoneinfo.sh; a name IANA retired keeps its stock file.
    zoneinfos = sorted(glob.glob(os.path.join(POR, "zoneinfo-*.tgz")))
    if len(zoneinfos) != 1:
        sys.exit(f"ERROR: expected one zoneinfo-*.tgz in {POR}, found {zoneinfos}")
    tz_done = 0
    with tarfile.open(zoneinfos[0], "r:gz") as tf:
        for m in tf.getmembers():
            if m.isfile() or m.islnk():
                w("usr/share/zoneinfo/" + os.path.normpath(m.name), tf.extractfile(m).read(), 0o644)
                tz_done += 1
    if tz_done < 500:
        sys.exit(f"ERROR: {zoneinfos[0]}: only {tz_done} zone files")
    for rel in ("etc/palm/timezone.txt", "usr/palm/ext-timezones.json"):
        wcopy(rel, os.path.join(SYSTEM, rel), 0o644)

    # 11c) com.palm.service.oauth: OAuth 2 sign-in for mail accounts
    # (Docs/EMAIL-MODERNIZATION-PLAN.md phase 2), a rootfs JS service new in CE.
    # Named com.palm.* so that run-js-service starts it as it starts Palm's own:
    # as root, outside a jail, sending on the private bus. Any other name is
    # jailed (no /var/palm/data to keep tokens in) and held to the public bus.
    log("tier: CE OAuth token service (com.palm.service.oauth)")
    rel = "usr/palm/services/" + OAUTH_SERVICE
    if system_files(rel) != set(OAUTH_SERVICE_FILES):
        sys.exit(f"ERROR: system/{rel} holds {sorted(system_files(rel))}, expected {sorted(OAUTH_SERVICE_FILES)}")
    for f in OAUTH_SERVICE_FILES:
        wcopy(f"{rel}/{f}", os.path.join(SYSTEM, rel, f), 0o644)
    for rel in OAUTH_BUS_FILES:
        wcopy(rel, os.path.join(SYSTEM, rel), 0o644)

    # 11d) the mail sign-in page (apps/com.palm.app.signin) and the account types
    # it signs in (system/usr/palm/public/accounts/com.palm.oauth.*): phase 3.
    log("tier: mail sign-in page and OAuth account types")
    signin_src = os.path.join(PROJ, "apps", SIGNIN_APP)
    n_signin = 0
    for dp, dns, fns in os.walk(signin_src):
        dns.sort()
        for fn in sorted(fns):
            rel = os.path.relpath(os.path.join(dp, fn), signin_src)
            wcopy(f"usr/palm/applications/{SIGNIN_APP}/{rel}", os.path.join(dp, fn), 0o644)
            n_signin += 1
    if not os.path.exists(os.path.join(signin_src, "source", "MailSignIn.js")) or n_signin < 5:
        sys.exit(f"ERROR: apps/{SIGNIN_APP} is incomplete ({n_signin} files)")
    for tid in OAUTH_TEMPLATES:
        rel = f"usr/palm/public/accounts/{tid}"
        files = system_files(rel)
        if f"{tid}.json" not in files:
            sys.exit(f"ERROR: system/{rel} has no {tid}.json")
        tj = json.load(open(os.path.join(SYSTEM, rel, f"{tid}.json")))
        if tj.get("templateId") != tid or tj["validator"]["customUI"]["appId"] != SIGNIN_APP:
            sys.exit(f"ERROR: system/{rel}/{tid}.json: wrong templateId or sign-in page")
        for f in sorted(files):
            wcopy(f"{rel}/{f}", os.path.join(SYSTEM, rel, f), 0o644)

    # 12) rootcertsupdate : FULL build-time replay of the trust-store update.
    # postinst (3.x path): install scripts to /etc/ssl/scripts, then deploycerts:
    # drop expired certs + dead links from /etc/ssl/certs/trustedcerts, move the
    # new Mozilla roots in with hash links, rebuild ca-certificates.crt from the
    # final *.pem set, and regenerate calinks.tgz (unpacked into
    # /var/ssl/trustedcerts by /etc/event.d/certstoreinit on a fresh /var).
    # Host openssl stands in for the device's 0.9.8: link names use
    # -subject_hash_old (0.9.8's `-hash` algorithm).
    log(f"tier: rootcertsupdate replay ({os.path.basename(IPK['rootcerts'])})")
    d = ipk_extract_data(IPK["rootcerts"], os.path.join(tmp, "rootcerts"))
    S = os.path.join(d, "usr/palm/applications/com.palm.rootcertsupdate/scripts")
    for sh in ("cleancerts.sh", "deploycerts.sh", "movecerts.sh", "verifylinks.sh"):
        wcopy(f"etc/ssl/scripts/{sh}", os.path.join(S, sh), 0o755)
    wcopy("etc/ssl/scripts/root-certs.tar.gz", os.path.join(S, "root-certs.tar.gz"), 0o644)
    newdir = os.path.join(tmp, "newcerts")
    os.makedirs(newdir)
    with tarfile.open(os.path.join(S, "root-certs.tar.gz")) as tf:
        tf.extractall(newdir, filter="data")

    kept = {}      # certname -> bytes (stock certs that survive)
    final = set()  # every member name (relative to trustedcerts/) that will exist
    stock_trusted = {n[len(TRUSTED_PFX):]: e for n, e in stock.items()
                     if n.startswith(TRUSTED_PFX) and n != TRUSTED_PFX.rstrip("/")}
    # Pin the host openssl by assertion: every stock hash link must be
    # reproduced by our -subject_hash_old, or the 140+ links we generate below
    # are all wrong and nothing verifies. Failing here beats a dead trust store.
    ossl_ver = subprocess.run(["openssl", "version"], capture_output=True,
                              text=True).stdout.strip()
    n_links_checked = 0
    for name, e in sorted(stock_trusted.items()):
        if e["type"] != "link" or "." not in name:
            continue
        target = stock_trusted.get(e["link"])
        if not target or target["type"] != "file" or not cert_ok(target["data"]):
            continue
        want = name.rsplit(".", 1)[0]
        got = cert_hash_old(target["data"])
        if got != want:
            sys.exit(f"ERROR: host openssl ({ossl_ver}) hashes {e['link']} as {got}, "
                     f"but stock links it as {want} -- -subject_hash_old does not "
                     "match the device's 0.9.8 algorithm on this host")
        n_links_checked += 1
    if n_links_checked == 0:
        sys.exit("ERROR: no stock hash links found to validate the host openssl against")
    log(f"  host openssl validated against {n_links_checked} stock hash links ({ossl_ver})")
    NEAR_EXPIRY_DAYS = 90
    n_exp = 0
    for name, e in sorted(stock_trusted.items()):
        if e["type"] == "link":
            continue                       # all hash links are regenerated below
        if not name.lower().endswith(CERT_EXTS) or not cert_ok(e["data"]):
            final.add(name)                # non-cert file: keep untouched
            continue
        if cert_expired(e["data"], build_epoch):
            n_exp += 1
            continue                       # dropped -> lands in removes
        na = cert_not_after(e["data"])
        if na is not None and na - build_epoch < NEAR_EXPIRY_DAYS * 86400:
            log(f"  note: stock cert {name} expires in {(na - build_epoch) // 86400}d "
                "-- the next bake may drop it")
        kept[name] = e["data"]
        final.add(name)
    kept_fps = {cert_fingerprint(b) for b in kept.values()}
    n_new = n_dup = 0
    for fn in sorted(os.listdir(newdir)):
        full = os.path.join(newdir, fn)
        if not os.path.isfile(full) or not fn.lower().endswith(CERT_EXTS):
            continue
        b = open(full, "rb").read()
        if not cert_ok(b) or cert_expired(b, build_epoch):
            continue
        if cert_fingerprint(b) in kept_fps:
            n_dup += 1
            final.add(fn) if fn in stock_trusted else None
            continue
        w(f"etc/ssl/certs/trustedcerts/{fn}", b, 0o644)
        kept[fn] = b
        final.add(fn)
        n_new += 1
    # regenerate ALL hash links (deterministic: certs sorted by name)
    by_hash = {}
    for name in sorted(k for k in kept):
        h = cert_hash_old(kept[name])
        if h is None:
            sys.exit(f"ERROR: cannot hash cert {name}")
        by_hash.setdefault(h, []).append(name)
    links = {}   # linkname -> certname
    for h, names in by_hash.items():
        for i, name in enumerate(names):
            links[f"{h}.{i}"] = name
    for ln, name in sorted(links.items()):
        symlink(f"etc/ssl/certs/trustedcerts/{ln}", name)
    final |= set(links)
    removes += [f"/etc/ssl/certs/trustedcerts/{n}" for n in sorted(stock_trusted)
                if n not in final and n not in links]
    # ca-certificates.crt = concatenation of the final *.pem set (postinst: cat *.pem)
    bundle = b"".join(kept[n] if kept[n].endswith(b"\n") else kept[n] + b"\n"
                      for n in sorted(kept) if n.lower().endswith(".pem"))
    w("etc/ssl/certs/ca-certificates.crt", bundle, 0o644)
    # calinks.tgz: hash links pointing back into /etc — certstoreinit unpacks
    # this into /var/ssl/trustedcerts on first boot (fresh /var after a flash)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for ln, name in sorted(links.items()):
            ti = tarfile.TarInfo(ln)
            ti.type = tarfile.SYMTYPE
            ti.linkname = f"../../../etc/ssl/certs/trustedcerts/{name}"
            ti.mtime = 0
            tf.addfile(ti)
    gz = io.BytesIO()
    with gzip.GzipFile(fileobj=gz, mode="wb", mtime=0) as g:
        g.write(buf.getvalue())
    w("etc/ssl/certs/calinks.tgz", gz.getvalue(), 0o644)
    log(f"  certs: {len(kept)} final ({n_new} new, {n_dup} already present, "
        f"{n_exp} expired dropped), {len(links)} hash links, "
        f"bundle {len(bundle)//1024}KB")

    # 13) UberKernel : replace the /boot kernel files + /lib/modules kernel
    # modules. /boot is populated from the rootfs tarball's ./boot/ entries at
    # flash time (boot-images.tar.gz holds only logos), so replacing
    # ./boot/uImage-* here is what the device boots. Kept vermagic
    # (2.6.35-palm-tenderloin) means stock modules still load; only the shipped
    # subset is replaced. Owned by kernel-image-* -> harness regens that md5sums.
    log(f"tier: UberKernel ({os.path.basename(IPK['kernel'])})")
    d = ipk_extract_data(IPK["kernel"], os.path.join(tmp, "uber"))
    kbase = os.path.join(
        d, "usr/palm/applications/org.webosinternals.kernels.uber-kernel-touchpad/additional_files")
    kn = 0
    for sub in ("boot", "lib/modules"):
        base = os.path.join(kbase, sub)
        for dp, _dn, fns in os.walk(base):
            for fn in fns:
                full = os.path.join(dp, fn)
                rel = os.path.relpath(full, kbase)
                wcopy(rel, full, 0o644)
                kn += 1
    log(f"  {kn} kernel files (uImage/System.map/config + modules)")
    # 3.3.0: the grainy-audio fix (WM8994 FLL relock) -- the same UberKernel
    # 3.0.5-93 source and config plus one patch (packages/uberkernel-audiotest).
    # Only uImage and its System.map change; modules and config stay the ipk's.
    KIMG = "boot/uImage-2.6.35-palm-tenderloin"
    UBER_MD5, AUDIO_MD5 = "f120c02c5b300735b03d4ce796c25dc7", "07cf43b36b9d38c6d23d30bac4f2ab9f"
    if md5(open(os.path.join(kbase, KIMG), "rb").read()) != UBER_MD5:
        sys.exit("ERROR: the UberKernel ipk's uImage is not the 3.0.5-93 the audio fix was built on")
    kpre = os.path.join(PROJ, "packages", "uberkernel-audiotest", "prebuilt")
    kdata = open(os.path.join(kpre, KIMG), "rb").read()
    if md5(kdata) != AUDIO_MD5:
        sys.exit("ERROR: packages/uberkernel-audiotest/prebuilt uImage is not the tested build")
    w(KIMG, kdata, 0o644)
    wcopy("boot/System.map-2.6.35-palm-tenderloin",
          os.path.join(kpre, "boot/System.map-2.6.35-palm-tenderloin"), 0o644)

    # 14) Preware : PRELOAD, exactly like the App Catalog and Maps. Staged under
    # /usr/palm/ipkgs and installed to cryptofs on first boot, so Preware's OWN
    # postinst runs. That postinst natively does everything the previous BAKED
    # tier had to replay by hand -- the ipkgservice binary, its dbus service for
    # both hubs, the ls2 roles, the upstart job, and the ipkg feed/config
    # seeding -- so none of that is written into the rootfs any more.
    log(f"tier: Preware PRELOAD ({os.path.basename(IPK['preware'])})")
    pw_ipk_name = os.path.basename(IPK["preware"])
    PW_STAGE = "usr/palm/ipkgs/org.webosinternals.preware"
    w(f"{PW_STAGE}/{pw_ipk_name}", open(IPK["preware"], "rb").read(), 0o644)
    d = ipk_extract_data(IPK["preware"], os.path.join(tmp, "preware"))
    pw_icon_src = os.path.join(d, "usr/palm/applications/org.webosinternals.preware/icon.png")
    if not os.path.isfile(pw_icon_src):
        sys.exit(f"ERROR: {pw_ipk_name}: no icon.png in payload to stage as the preload icon")
    w(f"{PW_STAGE}/org.webosinternals.preware-icon.png",
      open(pw_icon_src, "rb").read(), 0o644)
    pw_ver = pw_ipk_name.split("_")[1]
    w(f"{PW_STAGE}/manifest.json", json.dumps({
        "id": "org.webosinternals.preware",
        "version": pw_ver,
        "loc_name": "Preware",
        "vendor": "WebOS Internals",
        "ipkgUrl": f"file:///{PW_STAGE}/{pw_ipk_name}",
        "iconUrl": f"file:///{PW_STAGE}/org.webosinternals.preware-icon.png",
    }, indent=1).encode("utf-8"), 0o644)
    log(f"  staged {PW_STAGE}/{pw_ipk_name} (+icon, +manifest)")

    # Preware's feed seeding still has to be generated here, even though its
    # postinst now runs for real as a preload: first-use RE-INITIALIZES the
    # cryptofs store, wiping anything the postinst wrote, and nothing re-runs
    # it (observed on 600018 -- empty feed list 47s after OOBE). ce-cryptofs-seed
    # replays this script after first use. Derived from Preware's own postinst
    # so the feed list is never transcribed by hand.
    papp = os.path.join(d, "usr/palm/applications/org.webosinternals.preware")
    post = open(os.path.join(papp, "control", "postinst")).read()
    A_VER = "# Extract the OS version"
    A_SVC = "# Remove the obsolete Package Manager Service"
    A_CFG = "# Create the ipkg config and database areas"
    for a in (A_VER, A_SVC, A_CFG):
        if post.count(a) != 1:
            sys.exit(f"ERROR: Preware postinst anchor {a!r} found {post.count(a)}x "
                     "— upstream restructured it; re-check the feed-seed extraction")
    ver_block = post[post.index(A_VER):post.index(A_SVC)]
    cfg_block = post[post.index(A_CFG):]
    if "src/gz webosinternals " not in cfg_block or "modernize" not in cfg_block:
        sys.exit("ERROR: extracted Preware feed block is missing expected feeds")
    # The postinst ends with `exit 0`; anything appended after it is DEAD CODE.
    # Caught by running the generated script in a sandbox: the feeds seeded but
    # the status stanzas below never ran. Strip the trailing exit.
    cfg_block = re.sub(r"\nexit 0\s*$", "\n", cfg_block)
    if re.search(r"^exit 0", cfg_block, re.M):
        sys.exit("ERROR: Preware feed block still contains an early `exit 0` — "
                 "anything appended after it would be dead code")

    # Our own addition: ipkg status stanzas for the packages this image
    # BAKES into the rootfs. ipkg has no record of them, and Preware's
    # isInstalled check is a pure name match against the status file, so
    # without these it offers them as fresh installs. Description doubles as
    # Preware's display title for a package that is in no feed.
    # NB Preware is deliberately NOT in this list any more: as a PRELOAD its
    # own install writes a real ipkg status stanza, and seeding a second one
    # here would give it two (TEST-PLAN section 6 asserts exactly one each).
    STATUS_SEED_DESC = {
        "govnah": "Govnah",
        "synergy": "Synergy Revival shared runtime",
        "backup": "Backup and Restore (woce-backup)",
        "videos": "Videos (webOS CE player)",
        "calculator": "Calculator (webOS CE)",
    }
    # Packages whose EFFECTS this image bakes, rather than the package itself.
    # A 3.0.5 device installs these through Preware; their postinst copies a
    # payload out of /media/cryptofs/apps/usr/palm/applications/<id>/files into
    # /usr. CE bakes the patched result directly, so the package is redundant
    # here -- but nothing on the device says so, because there is no app
    # directory and no staged preload to recognise it by.
    #
    # That matters for the 3.0.5 -> CE restore. The staging directory IS an app
    # directory as far as the backup is concerned, so it gets archived and put
    # back: ~2.5MB of dead payload on a device that needs none of it, and
    # browser-tls13 even carries an appinfo.json, so it can surface as a junk
    # launcher icon. Seeding the status stanza makes restore see them as
    # already installed and skip them, and makes Preware report them honestly
    # instead of offering them as fresh installs.
    #
    # Deliberately the version CE bakes, so a genuinely newer build in a feed
    # still shows as an update -- these are security patches; being able to
    # take a newer one matters more than pinning.
    PATCH_SEED = {
        "browser":     ("org.webosinternals.browser-tls13",     "TLS 1.3 for the browser (Pre-loaded)"),
        "downloadmgr": ("org.webosinternals.downloadmgr-tls13", "TLS 1.3 for the download manager (Pre-loaded)"),
        "luna":        ("org.webosinternals.luna-tls13",        "TLS 1.3 for LunaSysMgr (Pre-loaded)"),
        "mail":        ("org.webosinternals.mail-tls13",        "TLS 1.3 for mail (Pre-loaded)"),
        "rootcerts":   ("com.palm.rootcertsupdate",             "Updated root certificates (Pre-loaded)"),
        "media_tls":   ("org.webosarchive.media-tls13",         "Media TLS 1.3 (Pre-loaded)"),
    }
    for pkey, (pname, pdesc) in PATCH_SEED.items():
        STATUS_SEED_DESC[pkey] = pdesc
    # curl-tls13, ntpdate-sync and the notifications patch are baked by the
    # community-firstuse layer / the language tier, so they are not in IPK;
    # resolve them straight from AddToImage by the same rule.
    EXTRA_PATCH_SEED = {
        "org.webosinternals.curl-tls13":  "TLS 1.3 curl (Pre-loaded)",
        "org.webosinternals.ntpdate-sync": "Time sync (Pre-loaded)",
        "org.webosinternals.patches.notifications-advanced-reset-options":
            "Advanced reset options (Pre-loaded)",
    }
    # (package-name, ipk-path, description). The name is NOT derived from the
    # filename for the patch set: com.palm_.rootcertsupdate_*.ipk carries that
    # underscore quirk, so splitting on "_" would seed a stanza for a package
    # called "com.palm".
    seed_specs = []
    for skey in ("govnah", "synergy", "backup", "videos", "calculator"):
        sipk = IPK[skey]
        seed_specs.append((os.path.basename(sipk).split("_")[0], sipk,
                           STATUS_SEED_DESC[skey]))
    for pkey, (pname, pdesc) in PATCH_SEED.items():
        seed_specs.append((pname, IPK[pkey], pdesc))
    for pname, pdesc in EXTRA_PATCH_SEED.items():
        seed_specs.append((pname, ati_ipk(POR, pname), pdesc))

    # Shared with ce-preload-versions.sh (STATUS_LOCK there): mkdir is atomic.
    # In /tmp, so a holder that dies leaves nothing past a reboot.
    STATUS_LOCK_SH = (
        "L=/tmp/ce-ipkg-status.lock\n"
        "_w=0\n"
        "until mkdir $L 2>/dev/null; do\n"
        '   _w=$((_w+1)); [ $_w -ge 60 ] && { echo "status lock held for 60s -- going ahead"; L=; break; }\n'
        "   sleep 1\n"
        "done\n"
        "[ -n \"$L\" ] && trap 'rmdir $L 2>/dev/null' EXIT\n")
    stanzas = ""
    for pkg, sipk, pdesc in seed_specs:
        arch = os.path.basename(sipk).rsplit("_", 1)[-1][:-len(".ipk")]
        stanzas += (
            f'if ! grep -q "^Package: {pkg}$" $APPS/usr/lib/ipkg/status 2>/dev/null ; then\n'
            "   mkdir -p $APPS/usr/lib/ipkg\n"
            "   {\n"
            '      echo ""\n'
            f'      echo "Package: {pkg}"\n'
            f'      echo "Version: {ipk_version(sipk)}"\n'
            '      echo "Depends: "\n'
            '      echo "Status: install ok installed"\n'
            f'      echo "Architecture: {arch}"\n'
            f'      echo "Description: {pdesc}"\n'
            '      echo "Installed-Time: $(date +%s)"\n'
            '      echo ""\n'
            "   } >> $APPS/usr/lib/ipkg/status\n"
            "fi\n"
        )

    w("usr/palm/ce-seed/preware-seed.sh",
      "#!/bin/sh\n"
      "# GENERATED by bake.py -- the feed half of Preware's own postinst\n"
      "# (org.webosinternals.preware/control/postinst), plus CE ipkg status\n"
      "# stanzas for the packages this image bakes. Run once per flash by\n"
      "# /etc/event.d/ce-cryptofs-seed, AFTER first use (the cryptofs store is\n"
      "# re-initialized during first-use, so anything written before is lost).\n"
      "# Do not edit: change Preware's postinst, or bake.py.\n"
      "\n"
      "APPS=/media/cryptofs/apps\n"
      "# check: exit 0 only when every CE status stanza is present (writes nothing)\n"
      'if [ "$1" = check ]; then\n'
      "   for _p in " + " ".join(pkg for pkg, _i, _d in seed_specs) + " ; do\n"
      '      grep -q "^Package: $_p$" $APPS/usr/lib/ipkg/status 2>/dev/null || exit 1\n'
      "   done\n"
      "   exit 0\n"
      "fi\n"
      '[ -d "$APPS" ] || { echo "no $APPS -- cryptofs not ready"; exit 1; }\n'
      "\n"
      + ver_block + cfg_block + "\n"
      # The status file has three writers at first boot: ipkg (app-install's
      # preload pass rewrites the whole file), ce-preload-versions (rewrites it
      # too) and these appends. An append that lands while another writer has
      # the file read lands in the old copy and is lost: 600121 and 600126 each
      # dropped one stanza that way (Videos, Calculator). CE's two writers share
      # a lock; both wait out a running install.
      + STATUS_LOCK_SH +
      "_w=0\n"
      # ipkg and the installer utility, not app-install as a whole: its
      # notification tail takes a minute after the last install.
      "while pidof ipkg ipkg-cl ApplicationInstallerUtility > /dev/null 2>&1; do\n"
      '   _w=$((_w+1)); [ $_w -ge 120 ] && { echo "an install still running after 120s -- going ahead"; break; }\n'
      "   sleep 1\n"
      "done\n"
      + stanzas +
      # Report what was actually seeded. The job used to log "govnah=N synergy=N"
      # with the two names hardcoded; the list has since grown to include the
      # backup app and every patch package whose effects CE bakes, so that
      # message under-reported by nine and read like a partial failure.
      "\n_seeded=0\n"
      "for _p in " + " ".join(pkg for pkg, _i, _d in seed_specs) + " ; do\n"
      '   grep -q "^Package: $_p$" $APPS/usr/lib/ipkg/status 2>/dev/null && '
      "_seeded=$((_seeded+1))\n"
      "done\n"
      f'echo "CE status stanzas present: $_seeded of {len(seed_specs)}"\n'
      "\nexit 0\n", 0o755)
    log("  preware-seed.sh derived from Preware's own postinst "
        f"({len(cfg_block.splitlines())} feed lines + {len(seed_specs)} status stanzas)")

    # 14c) Govnah : BAKED, same shape as Preware — app dir plus a root service
    # its postinst normally installs under /var (binary, dbus service, ls2
    # roles, upstart job); replay all of it statically. Pairs with the baked
    # UberKernel (governors/profiles UI).
    log(f"tier: Govnah BAKED ({os.path.basename(IPK['govnah'])})")
    d = ipk_extract_data(IPK["govnah"], os.path.join(tmp, "govnah"))
    bake_tree(d)
    gapp = os.path.join(d, "usr/palm/applications/org.webosinternals.govnah")
    GID = "org.webosinternals.govnah"
    wcopy(f"usr/sbin/{GID}", os.path.join(gapp, "bin", GID), 0o755)
    gdbus = open(os.path.join(gapp, "dbus", f"{GID}.service")).read()
    gdbus = sure_replace(gdbus, "Exec=/var/usr/sbin/", "Exec=/usr/sbin/",
                         "govnah dbus", count=1)
    w(f"usr/share/dbus-1/system-services/{GID}.service", gdbus, 0o644)
    w(f"usr/share/dbus-1/services/{GID}.service", gdbus, 0o644)
    grole = open(os.path.join(gapp, "dbus", f"{GID}.json")).read()
    grole = sure_replace(grole, '"exeName":"/var/usr/sbin/', '"exeName":"/usr/sbin/',
                         "govnah role", count=1)
    for scope in ("prv", "pub"):
        w(f"usr/share/ls2/roles/{scope}/{GID}.json", grole, 0o644)
    gup = open(os.path.join(gapp, "upstart", GID)).read()
    gup = sure_replace(gup, "exec /var/usr/sbin/", "exec /usr/sbin/",
                       "govnah upstart", count=1)
    w(f"etc/event.d/{GID}", gup, 0o644)
    # Settings-tab placement, same keyword mechanism as USB Settings (15b)
    ginfo = json.loads(open(os.path.join(gapp, "appinfo.json")).read())
    ginfo.setdefault("keywords", [])
    if "wosa-settings" not in ginfo["keywords"]:
        ginfo["keywords"].append("wosa-settings")
    w(f"usr/palm/applications/{GID}/appinfo.json",
      json.dumps(ginfo, indent=4) + "\n", 0o644)

    # 15) USB settings : BAKED. App/package/service trees as shipped, plus the
    # postinst's system integration replayed statically: daemons to /usr/bin,
    # upstart job to /etc/event.d, JS-service role + dbus launcher to the
    # static /usr/share locations (postinst used /var/palm — runtime equivalents).
    # The OTG-arm write is skipped: usbctl-watchd arms at first idle boot.
    log(f"tier: USB settings BAKED ({os.path.basename(IPK['usb'])})")
    d = ipk_extract_data(IPK["usb"], os.path.join(tmp, "usb"))
    bake_tree(d)
    uapp = os.path.join(d, "usr/palm/applications/com.webosarchive.usbsettings")
    USVC = "com.webosarchive.usbsettings.service"
    wcopy("usr/bin/usbctl-jsservice", os.path.join(uapp, "usbctl-jsservice.sh"), 0o755)
    wcopy("usr/bin/usbctl-watchd", os.path.join(uapp, "usbctl-watchd.sh"), 0o755)
    wcopy("usr/bin/usbdevmon", os.path.join(uapp, "usbdevmon"), 0o755)
    wcopy("etc/event.d/usbctl-watchd", os.path.join(uapp, "usbctl-watchd.conf"), 0o644)
    # 15a) the storage MOUNTPOINT must pre-exist in the rootfs. usbctl-watchd
    # 1.1.9 moved the mount OUT of /media/internal (mtools-backed file managers
    # such as Internalz read that partition's FAT directly and show a stick
    # mounted inside it as an empty folder) to a plain /media directory. Its own
    # `mkdir -p` cannot create that on CE, where / is mounted READ-ONLY at
    # runtime -- the script then falls back to the in-partition path and the bug
    # comes right back. So bake the directory the same way as the
    # synergy-runtime bind target: a placeholder file makes the flash create it,
    # and the mount masks it. Stock already ships /media/{card,cf,hdd,mmc1,...}
    # this way, so this only adds a sibling.
    #
    # The path is READ OUT OF the script rather than transcribed, so a later ipk
    # that moves the mountpoint again is followed automatically; a version that
    # goes back inside /media/internal needs no directory at all.
    watchd_sh = open(os.path.join(uapp, "usbctl-watchd.sh")).read()
    m = re.search(r"^MNT=(/\S+)", watchd_sh, re.M)
    if not m:
        sys.exit("ERROR: no MNT= default in usbctl-watchd.sh -- the USB mountpoint "
                 "cannot be baked, and the read-only root cannot create it at runtime")
    usb_mnt = m.group(1).rstrip("/")
    if usb_mnt.startswith("/media/internal"):
        log(f"  USB mountpoint {usb_mnt} is inside /media/internal (writable) "
            f"-- nothing to bake")
    else:
        w(usb_mnt.lstrip("/") + "/.keep",
          "webOS CE: mountpoint for a USB mass-storage stick (see "
          "usbctl-watchd); this placeholder only exists so the flash creates "
          "the directory on the read-only root.\n", 0o644)
        log(f"  USB mountpoint {usb_mnt} baked (read-only root cannot mkdir it)")
    urole = json.dumps({
        "role": {"exeName": "js", "type": "regular", "allowedNames": [USVC]},
        "permissions": [{"service": USVC, "inbound": ["*"], "outbound": ["*"]}],
    })
    for scope in ("prv", "pub"):
        w(f"usr/share/ls2/roles/{scope}/{USVC}.json", urole, 0o644)
    usb_svcfile = (f"[D-BUS Service]\nName={USVC}\n"
                   f"Exec=/usr/bin/usbctl-jsservice /usr/palm/services/{USVC}\n")
    # both hubs, different static dirs (per /etc/ls2/ls-{private,public}.conf):
    # private reads dbus-1/system-services, public reads dbus-1/services
    w(f"usr/share/dbus-1/system-services/{USVC}.service", usb_svcfile, 0o644)
    w(f"usr/share/dbus-1/services/{USVC}.service", usb_svcfile, 0o644)

    # 15b) launcher placement: USB Settings belongs on the Settings tab. The
    # launcher's predefined-designator marshal sends every non-"com.palm.*
    # +Palm/HP-vendor" app to the 'User' (Downloads) page, so third-party ids
    # can never reach Settings that way. The keyword mechanism can: enable
    # PreferAppKeywordsForAppPlacement (its conf file doesn't exist stock, so
    # this ADDS a file, changing nothing else — apps without a mapped keyword
    # fall back to the predefined marshal exactly as before), map the private
    # keyword "wosa-settings" to the 'prefs' page designator, and stamp that
    # keyword into the baked USB appinfo.json.
    #
    # No IgnoreLegacyCustomizationFiles: with it set, LunaCE loads NEITHER
    # fallback file (/etc/palm/default-launcher-page-layout.json,
    # /usr/palm/default-dock-positions.json), whatever they hold, and silently
    # builds pages by category with an empty dock. Seen on 600115 after a Full
    # Erase and reproduced by clearing the saved launcher; HP's own layout at
    # the /etc/palm path failed the same way. Cause in LunaCE not found. So the
    # launcher reads the customization copies, as on 3.1.0, and
    # ce-firstboot-tweaks puts CE's layout there (bake_launcher_layout).
    w("etc/palm/launcher3/launcher_operational_settings.conf",
      "[Main]\nPreferAppKeywordsForAppPlacement=true\n", 0o644)
    bake_launcher_layout(tmp, sdata("./usr/palm/default-dock-positions.json"))
    # N\name renames a page: AppMonitor::pageNameFromDesignator prefers the
    # map's name over the designator and displays it .toUpper() ("games" ->
    # "GAMES"); the page-restore path renames saved pages too. The FAVORITES
    # page (a launcher built-in, designator "favorites" — not in the layout
    # json) is the one renamed to Games; Downloads keeps its stock name.
    w("etc/palm/launcher3/app-keywords-to-designator-map.txt",
      "[designators]\n"
      "1\\designator=apps\n"
      "2\\designator=downloads\n"
      "3\\designator=prefs\n"
      "3\\name=settings\n"
      "4\\designator=favorites\n"
      "4\\name=games\n"
      "size=4\n"
      "\n"
      "[keywords]\n"
      "1\\keyword=wosa-settings\n"
      "1\\designator=prefs\n"
      "size=1\n", 0o644)
    # The page name written above is the literal "games", which AppMonitor
    # displays .toUpper(). LunaSysMgr localizes page names through its own string
    # tables (/usr/palm/sysmgr/localization/<locale>/strings.json) — that is how
    # stock renders FAVORITES as FAVORITEN / FAVORIS / PREFERITI. Stock ships an
    # upper- AND a lower-case key per page ("FAVORITES" and "favorites"), so add
    # the matching pair. A locale with no known translation keeps the English
    # word, which is better than a missing key rendering as a raw designator.
    GAMES_L10N = {
        "de": ("SPIELE", "Spiele"),
        "es": ("JUEGOS", "Juegos"),
        "fr": ("JEUX", "Jeux"),
        "it": ("GIOCHI", "Giochi"),
    }
    games_done = []
    for name in sorted(n for n in stock
                       if n.startswith(SYSMGR_L10N_PFX) and n.endswith("/strings.json")):
        locale = name[len(SYSMGR_L10N_PFX):].split("/")[0]
        upper, lower = GAMES_L10N.get(locale.split("_")[0], ("GAMES", "Games"))
        tbl = json.loads(sdata(name).decode("utf-8"))
        tbl["GAMES"], tbl["games"] = upper, lower
        w(name[2:], json.dumps(tbl, ensure_ascii=False, indent=1).encode("utf-8"), 0o644)
        games_done.append(f"{locale}={upper}")
    if not games_done:
        sys.exit("ERROR: no sysmgr strings.json found to localize the GAMES page")
    log("  GAMES page localized: " + ", ".join(games_done))

    # 15b-2) Default search engine -> DuckDuckGo Lite.
    # Google now refuses this device's user-agent, and its result page does not
    # render in this browser even when the UA is spoofed, so the stock default is
    # simply broken. The google entry is REPLACED rather than demoted: leaving a
    # provider that cannot work is worse than not offering it.
    #
    # Two places define search providers and both are handled here:
    #   * /usr/palm/universalsearchmgr/resources/<locale>/UniversalSearchList.json
    #     - the "Just type" list, one file per locale, plus defaultSearchEngine
    #   * com.palm.app.browser's URLSearch.js `defaultSearchPreferences`
    #     - a hardcoded FALLBACK used before/without the universal list; it merges
    #       the universal list at runtime (#{searchTerms} -> {$query}), so this is
    #       only the fallback, but it still named Google.
    log("tier: default search engine -> DuckDuckGo Lite")
    DDG_ICON = os.path.join(POR, "search-icons")
    wcopy("usr/lib/luna/system/luna-applauncher/images/search-icon-duckduckgo.png",
          os.path.join(DDG_ICON, "search-icon-duckduckgo.png"), 0o644)
    wcopy("usr/palm/applications/com.palm.app.browser/images/list-icon-duckduckgo.png",
          os.path.join(DDG_ICON, "list-icon-duckduckgo.png"), 0o644)
    DDG_ENTRY = {
        "category": "search",
        "displayName": "DuckDuckGo",
        "enabled": True,
        "iconFilePath": "/usr/lib/luna/system/luna-applauncher/images/search-icon-duckduckgo.png",
        "id": "duckduckgo",
        "type": "web",
        # the /lite/ endpoint: no JS, tiny markup -- it actually renders here
        "url": "https://lite.duckduckgo.com/lite/?q=#{searchTerms}",
        "version": 2,
    }
    usl = sorted(n for n in stock
                 if n.startswith(USEARCH_PFX) and n.endswith("/UniversalSearchList.json"))
    if not usl:
        sys.exit("ERROR: no UniversalSearchList.json found -- the search-engine tier "
                 "cannot silently do nothing")
    for name in usl:
        d = json.loads(sdata(name).decode("utf-8"))
        lst = d.get("UniversalSearchList", [])
        had_google = any(e.get("id") == "google" for e in lst)
        d["UniversalSearchList"] = [DDG_ENTRY] + [e for e in lst if e.get("id") != "google"]
        d.setdefault("SearchPreference", {})["defaultSearchEngine"] = DDG_ENTRY["id"]
        w(name[2:], json.dumps(d, indent=1, ensure_ascii=False).encode("utf-8"), 0o644)
        if not had_google:
            log(f"  note: {name[2:]} had no google entry (already patched?)")
    log(f"  {len(usl)} locale search list(s) -> DuckDuckGo default")
    # browser fallback list
    URLS = "usr/palm/applications/com.palm.app.browser/source/URLSearch.js"
    js = sdata("./" + URLS).decode("utf-8")
    js = sure_replace(js,
        '\t\ttitle: "Google",\n'
        '\t\t//url: "http://www.google.com/m/search?client=ms-palm-webOS&channel=bm&q={$query}",\n'
        '\t\turl: "http://www.google.com/search?q={$query}",\n'
        '\t\ticon: "list-icon-google.png"',
        '\t\ttitle: "DuckDuckGo",\n'
        '\t\turl: "https://lite.duckduckgo.com/lite/?q={$query}",\n'
        '\t\ticon: "list-icon-duckduckgo.png"',
        "browser URLSearch.js google fallback", count=1)
    # address-bar suggestions: stock lists bookmarks, then the 50 newest history
    # matches, newest first, with no ranking: typing "webosarchive" put a deep
    # github.com/webOSArchive/... page above webosarchive.org itself. CE fetches more
    # history, merges it with the bookmarks and ranks by where the text matches (the
    # start of the host, then a label in it, then anywhere in the host, then path or
    # title), bookmarks before history, short URLs before deep ones, then recency.
    # Fragment-only variants collapse into one, and a site seen only through deep
    # pages also gets its bare origin as a suggestion.
    js = sure_replace(js,
        '\tgotBookmarksData: function(inSender, inResponse) {\n'
        '\t\tthis._searchResults = inResponse.results;\n'
        '\t\tif (this._searchResults.length >= this.maxSearchResults) {\n'
        '\t\t\tthis.finishShowSearchResults();\n'
        '\t\t} else {\n'
        '\t\t\tthis.fetchSearchResults("historyService", {orderBy:"date", limit:50});\n'
        '\t\t}\n'
        '\t},\n'
        '\tgotHistoryData: function(inSender, inResponse) {\n'
        '\t\tthis._searchResults = this._searchResults.concat(inResponse.results);\n',
        '\tgotBookmarksData: function(inSender, inResponse) {\n'
        '\t\t// CE: history is always asked too; both lists are ranked together\n'
        '\t\tthis._bookmarkResults = this._searchResults = inResponse.results || [];\n'
        '\t\tthis.fetchSearchResults("historyService", {orderBy:"date", limit:200});\n'
        '\t},\n'
        '\trankResults: function(inBookmarks, inHistory) {\n'
        '\t\tvar q = String(this._value || "").toLowerCase().replace(/^\\s+|\\s+$/g, "")\n'
        '\t\t\t.replace(/^[a-z]+:\\/\\//, "").replace(/^www\\./, "");\n'
        '\t\tvar hostq = q && !/\\s/.test(q), pathq = q.indexOf("/") >= 0, seen = {}, roots = {}, out = [];\n'
        '\t\tvar add = function(item, bm) {\n'
        '\t\t\tif (!item || !item.url) { return; }\n'
        '\t\t\tvar u = String(item.url), key = u.replace(/#.*$/, "").replace(/\\/$/, "").toLowerCase();\n'
        '\t\t\tif (seen[key]) {\n'
        '\t\t\t\t// an older visit without the #fragment: show that one\n'
        '\t\t\t\tvar o = seen[key];\n'
        '\t\t\t\tif (!bm && o.bm && u.indexOf("#") < 0 && String(o.item.url).indexOf("#") >= 0) { o.item = item; o.depth--; }\n'
        '\t\t\t\treturn;\n'
        '\t\t\t}\n'
        '\t\t\tvar m = /^([a-z]+:\\/\\/)([^\\/?#]*)([^?#]*)(\\?[^#]*)?(#.*)?$/i.exec(u) || [];\n'
        '\t\t\tvar host = (m[2] || "").toLowerCase().replace(/^www\\./, "");\n'
        '\t\t\tvar path = (m[3] || "").replace(/\\/+$/, "");\n'
        '\t\t\t// a typed path (webosarchive/webos) is matched against host + path\n'
        '\t\t\tvar t = pathq ? host + path.toLowerCase() : host, tier = 3;\n'
        '\t\t\tif (hostq && t) {\n'
        '\t\t\t\tif (t.indexOf(q) === 0) { tier = 0; }\n'
        '\t\t\t\telse if (t.indexOf("." + q) >= 0 || t.indexOf("-" + q) >= 0 || (pathq && t.indexOf("/" + q) >= 0)) { tier = 1; }\n'
        '\t\t\t\telse if (t.indexOf(q) >= 0) { tier = 2; }\n'
        '\t\t\t}\n'
        '\t\t\tvar depth = (path ? path.split("/").length - 1 : 0) + (m[4] ? 1 : 0) + (m[5] ? 1 : 0);\n'
        '\t\t\tif (depth === 0) { roots[host] = 1; }\n'
        '\t\t\tout.push(seen[key] = {item: item, tier: tier, bm: bm ? 0 : 1, depth: depth, i: out.length,\n'
        '\t\t\t\thost: host, origin: (m[1] || "http://") + (m[2] || "") + "/"});\n'
        '\t\t};\n'
        '\t\tvar i;\n'
        '\t\tfor (i = 0; i < inBookmarks.length; i++) { add(inBookmarks[i], true); }\n'
        '\t\tfor (i = 0; i < inHistory.length; i++) { add(inHistory[i], false); }\n'
        '\t\t// a host matched only through deep pages: offer the site itself too\n'
        '\t\tvar n = out.length;\n'
        '\t\tfor (i = 0; i < n; i++) {\n'
        '\t\t\tvar r = out[i];\n'
        '\t\t\tif (r.tier < 2 && !pathq && !roots[r.host]) {\n'
        '\t\t\t\troots[r.host] = 1;\n'
        '\t\t\t\tadd({url: r.origin, title: r.origin.replace(/^[a-z]+:\\/\\//i, "").replace(/\\/$/, "")}, false);\n'
        '\t\t\t\tout[out.length - 1].i = r.i - 0.5;\n'
        '\t\t\t}\n'
        '\t\t}\n'
        '\t\tout.sort(function(a, b) { return a.tier - b.tier || a.bm - b.bm || a.depth - b.depth || a.i - b.i; });\n'
        '\t\tvar res = [];\n'
        '\t\tfor (i = 0; i < out.length && res.length < this.maxSearchResults; i++) { res.push(out[i].item); }\n'
        '\t\treturn res;\n'
        '\t},\n'
        '\tgotHistoryData: function(inSender, inResponse) {\n'
        '\t\tthis._searchResults = this.rankResults(this._bookmarkResults || [], inResponse.results || []);\n',
        "browser URLSearch.js suggestion ranking", count=1)
    w(URLS, js, 0o644)

    # 15c) Exhibition (dock mode) Time face: CE adds a plain centred time+date
    # clock as the DEFAULT face. The stock trio (glass analog, digital flipper,
    # matte analog) is kept and still swipeable behind it. These are QML loaded
    # at runtime by LunaSysMgr, so this is a file drop — no binary patching.
    QMLSRC = os.path.join(HERE, "dockmode-clock")
    QMLDST = "usr/palm/sysmgr/uiComponents/DockModeTime"
    for fn in ("SimpleClock.qml", "Clocks.qml"):
        wcopy(f"{QMLDST}/{fn}", os.path.join(QMLSRC, fn), 0o644)
    log(f"tier: Exhibition clock QML -> {QMLDST} (SimpleClock default face)")

    uinfo = json.loads(open(os.path.join(uapp, "appinfo.json")).read())
    uinfo.setdefault("keywords", [])
    if "wosa-settings" not in uinfo["keywords"]:
        uinfo["keywords"].append("wosa-settings")
    w("usr/palm/applications/com.webosarchive.usbsettings/appinfo.json",
      json.dumps(uinfo, indent=4) + "\n", 0o644)

    # 15d) Backup : woce-backup replaces the stock com.palm.app.backup, which is
    # a dead UI over com.palm.service.backup -- that service uploaded to Palm's
    # storage and metadata servers, and has failed on its first real call since
    # they went dark in 2013. The replacement keeps the stock app id (so launcher
    # placement, the icon and every reference to it stay put) and writes
    # content-addressed backups to /media/internal/webos-backups instead.
    #
    # The ipk installs to /media/cryptofs/apps and its postinst does the system
    # integration. CE BAKES it at rootfs paths and replays that postinst here,
    # with one difference that matters: two of the things the postinst writes are
    # read exactly ONCE, at the startup of a daemon that runs long before it
    # (ls-hubd's role table, mojodb-luna's db8 admin caller list). That is why
    # upstream tells you to reboot after the first install. CE has no second boot
    # -- the first boot is the only boot -- so both are baked into the image and
    # are live from the very first launch.
    log(f"tier: Backup BAKED ({os.path.basename(IPK['backup'])})")
    BKID = "com.palm.app.backup"
    BKSVC = "com.palm.app.backup.service"
    BKAPP = f"usr/palm/applications/{BKID}"
    d = ipk_extract_data(IPK["backup"], os.path.join(tmp, "backup"))
    bk_device = os.path.join(d, BKAPP, "device")
    for req in ("woce-backupd.js", "woce-backupd.conf"):
        if not os.path.isfile(os.path.join(bk_device, req)):
            sys.exit(f"ERROR: {os.path.basename(IPK['backup'])}: no {BKAPP}/device/{req} "
                     "in the payload — the privileged helper cannot be replayed")

    # The privileged helper's own bootstrap has to stand down for the baked role,
    # and — just as important — has to recognise it. Upstream names ONE path,
    # /var/palm/ls2/roles/prv/woce-lunacall.json, and uses it for two different
    # questions: where to write the role, and (in ops.lunacall's `useOurs`)
    # whether the privileged identity is live at all. Baking the role at
    # /usr/share answers the second question yes while leaving that path empty,
    # so an unpatched daemon would silently fall back to the anonymous stock
    # luna-send and every db8 call would come back "access denied" — a working
    # grant, unused. So the constant is repointed at the baked file when it is
    # there, which fixes both uses at once.
    #
    # It must also stop writing its own copy: a second file claiming the same
    # service name makes ls-hubd throw "Attempting to add duplicate service name
    # to permission map" and drop BOTH grants, i.e. writing it would take out the
    # thing it exists to provide.
    #
    # Patched here rather than upstream so the ipk stays correct for a normal
    # Preware install, where /var is the only writable place for it.
    LUNACALL_ROLE = "usr/share/ls2/roles/prv/woce-lunacall.json"
    LUNACALL_ID = "com.palm.backup.privileged"
    bkd = open(os.path.join(bk_device, "woce-backupd.js"), encoding="utf-8").read()
    bkd = sure_replace(
        bkd,
        'var LUNACALL_ROLE     = "/var/palm/ls2/roles/prv/woce-lunacall.json";\n',
        "// webOS CE bakes this role into the read-only rootfs, where ls-hubd reads\n"
        "// it at boot -- so the grant is live on the very first boot with no reboot\n"
        "// to wait for, and there is nothing here left to write. Both paths are\n"
        "// named because the constant answers two questions: where the role lives,\n"
        "// and (ops.lunacall) whether the privileged identity is usable at all.\n"
        'var LUNACALL_ROLE_BAKED = "/' + LUNACALL_ROLE + '";\n'
        "var LUNACALL_ROLE     = existsSync(LUNACALL_ROLE_BAKED)\n"
        "                        ? LUNACALL_ROLE_BAKED\n"
        '                        : "/var/palm/ls2/roles/prv/woce-lunacall.json";\n',
        "woce-backupd: LUNACALL_ROLE prefers the baked role", count=1)
    bkd = sure_replace(
        bkd,
        "function ensureLunacallRole() {\n",
        "function ensureLunacallRole() {\n"
        "    // Baked by the image: already loaded by ls-hubd, and writing a second\n"
        "    // file claiming " + LUNACALL_ID + " would make it throw\n"
        "    // \"Attempting to add duplicate service name to permission map\" and\n"
        "    // drop BOTH grants. The baked one has to be the only one.\n"
        "    if (LUNACALL_ROLE === LUNACALL_ROLE_BAKED) {\n"
        "        log(\"lunacall role is baked into the image; nothing to write\");\n"
        "        return;\n"
        "    }\n",
        "woce-backupd: stand down for the baked lunacall role", count=1)
    # write it back into the payload BEFORE bake_tree, so /usr/bin/woce-backupd.js
    # (what upstart execs) and the copy inside the app bundle (what a manual
    # re-run of the postinst would install) can never disagree.
    open(os.path.join(bk_device, "woce-backupd.js"), "w", encoding="utf-8").write(bkd)

    # app + service + package trees at their real paths
    bk_baked = bake_tree(d)
    if f"{BKAPP}/appinfo.json" not in bk_baked:
        sys.exit(f"ERROR: {os.path.basename(IPK['backup'])}: payload has no {BKAPP}/appinfo.json")
    if not any(x.startswith(f"usr/palm/services/{BKSVC}/") for x in bk_baked):
        sys.exit(f"ERROR: {os.path.basename(IPK['backup'])}: payload ships no {BKSVC} tree")
    # stock app files the new build no longer ships (restore-index.html, the
    # localized resource bundles) would otherwise linger next to it
    bk_n_rm = 0
    for n in sorted(x for x in stock_names if x.startswith(f"./{BKAPP}/")):
        if n[2:] in bk_baked:
            continue
        removes.append(n[1:])
        bk_n_rm += 1
    log(f"  {len(bk_baked)} files baked, {bk_n_rm} stock backup-app files removed")

    # postinst replay (a): the privileged helper and its upstart job. The helper
    # must live OUTSIDE the app bundle -- /media/cryptofs is mounted nosuid and
    # the jail cannot reach it -- which is just as true of a baked bundle, so it
    # keeps the same /usr/bin home the postinst gives it.
    w("usr/bin/woce-backupd.js", bkd, 0o755)
    wcopy("etc/event.d/woce-backupd", os.path.join(bk_device, "woce-backupd.conf"), 0o644)

    # postinst replay (b): the helper's private luna-send. It cannot present
    # itself AS the backup service (ls-hubd treats an allowedName as permanently
    # owned by the first role to claim it), so it runs under its own name with
    # its own role -- and that name is what the db8 admin grant below keys on.
    # 0755, which is both what the postinst chmods it to and the only thing on
    # offer: harness.py gives every brand-new overlay file 755 or 644 by its
    # exec bit, so stock luna-send's tighter 0700 cannot be carried over here.
    w("usr/bin/woce-lunacall", sdata("./usr/bin/luna-send"), 0o755)
    w(LUNACALL_ROLE, json.dumps({
        "role": {"exeName": "/usr/bin/woce-lunacall", "type": "privileged",
                 "allowedNames": [LUNACALL_ID]},
        "permissions": [{"service": LUNACALL_ID, "inbound": ["*"], "outbound": ["*"]}],
    }, indent=4) + "\n", 0o644)

    # postinst replay (c): db8's admin role, which com.palm.db/internal/preBackup
    # -- the call the entire backup depends on -- is gated on. mojodb.conf grants
    # it by hardcoded caller name and has no API to extend, so the file is edited.
    #
    # TWO callers are granted, and both are load-bearing:
    #
    #   com.palm.backup.privileged  the helper's private luna-send. This is the
    #       one the ipk's own postinst adds, because a cryptofs-installed service
    #       has no way to get the grant for itself. Baked here in the same form
    #       ensureDbAdminGrant() writes, so the helper finds it already present
    #       and leaves the file alone.
    #   com.palm.app.backup.service the service itself. Baked at /usr/palm it is
    #       a ROM service with a real private-bus role, so its preBackup call
    #       REACHES com.palm.db directly instead of bouncing off the public bus.
    #       That changes the failure mode: unreachable ("Unknown method") is what
    #       makes the service retry through the helper, and "db: access denied"
    #       is not — it is a final answer, and the backup dies on its first step.
    #       Measured exactly that way on device before this grant was added.
    #       It is also simply the stock trust model: the entry this replaces,
    #       com.palm.service.backup, is Palm's own dead backup service.
    MOJO_ANCHOR = ('{"type":"db.role","object":"admin","caller":"com.palm.spacecadet",'
                   '"operations":{"*":"allow"}}')
    mojo = sdata("./etc/palm/mojodb.conf").decode("utf-8")
    mojo = sure_replace(
        mojo, MOJO_ANCHOR,
        MOJO_ANCHOR
        + ',\n\t\t\t{"type":"db.role","object":"admin","caller":"'
        + LUNACALL_ID + '","operations":{"*":"allow"}}'
        + ',\n\t\t\t{"type":"db.role","object":"admin","caller":"'
        + BKSVC + '","operations":{"*":"allow"}}',
        "mojodb.conf: db8 admin grants for the backup service and its helper",
        count=1)
    w("etc/palm/mojodb.conf", mojo, 0o644)

    # The JS service itself. Installed to cryptofs, LunaSysMgr generates its role
    # files into /var/palm/ls2 from /usr/palm/ls2/templates/Triton.{prv,pub};
    # baked at /usr/palm/services it is a ROM service (run-js-service reads roles
    # from /usr/share/ls2 for that path), so they are written statically here.
    #
    # outbound ["*"] on BOTH hubs, and that is not a detail. Triton.prv ships
    # outbound [], and a run with that shape hung the whole backup: ls-hubd
    # logged "does not have sufficient outbound permissions to communicate with
    # com.palm.activitymanager" and the service never answered again, not even
    # getBackupStatus. Stock's own com.palm.service.backup role is not the model
    # either -- its pub half is empty.
    bk_role = json.dumps({
        "role": {"exeName": "js", "type": "regular", "allowedNames": [BKSVC]},
        "permissions": [{"service": BKSVC, "inbound": ["*"], "outbound": ["*"]}],
    }, indent=4) + "\n"
    for scope in ("prv", "pub"):
        w(f"usr/share/ls2/roles/{scope}/{BKSVC}.json", bk_role, 0o644)
    # both hubs, different static dirs (per /etc/ls2/ls-{private,public}.conf).
    # Launched through run-js-service-nofork (written by the accountservices
    # tier, 19c) rather than run-js-service: this device's Node fork server has
    # already been caught wedging a long-lived JS service with no way out but a
    # kill, and a backup holds the service busy for minutes at a time with
    # 7200s command timeouts. The fork server only saves startup latency.
    bk_svcfile = (f"[D-BUS Service]\nName={BKSVC}\n"
                  f"Exec=/usr/bin/run-js-service-nofork -n /usr/palm/services/{BKSVC}\n")
    w(f"usr/share/dbus-1/system-services/{BKSVC}.service", bk_svcfile, 0o644)
    w(f"usr/share/dbus-1/services/{BKSVC}.service", bk_svcfile, 0o644)

    # The postinst's mkdir of /media/internal/.woce-backup is NOT replayed: the
    # Doctor writes no media volume, and the helper's own main() creates the job
    # tree at every start anyway.

    # 16) BT gamepad : payload is just the shim + udev rule (no app UI) — bake
    # those and replay the postinst's stock-file patches.
    # 15d) Videos: the CE video player. The app itself bakes like USB Settings;
    # two hand-offs point the stock entry points at it:
    #  - com.palm.app.videoplayer (the hidden stock player some apps launch by
    #    id) keeps its id and icon -- Messaging and Device Info reference them --
    #    and becomes a second install of the same Enyo player (index.html,
    #    appinfo, source/, css/, four images beside the untouched Mojo files);
    #  - Photos' album grid launches it for videos (patch in edit_photos()).
    # Its Tweaks toggle ("Pause video when minimized") rides into the cryptofs
    # seed next to the LunaCE definitions (tier 19b-c).
    log(f"tier: Videos app BAKED ({os.path.basename(IPK['videos'])})")
    d = ipk_extract_data(IPK["videos"], os.path.join(tmp, "videos"))
    # the ipk is the Preware feed package: its ce-install/ payload + postinst
    # replay this tier on a running device; the image does it here instead
    shutil.rmtree(os.path.join(d, "usr/palm/applications/com.palm.app.videos/ce-install"),
                  ignore_errors=True)
    bake_tree(d)
    VID = os.path.join(HERE, "videos-app")
    # the stock id hosts the same player: apps that launch com.palm.app.videoplayer
    # by id (MeTube, Messaging) make LunaSysMgr pre-create its card, so the card
    # must be the player, not a shim. Same file set the feed postinst installs.
    vapp = os.path.join(d, "usr/palm/applications/com.palm.app.videos")
    VPD = "usr/palm/applications/com.palm.app.videoplayer"
    for sub in ("source", "css"):
        for fn in sorted(os.listdir(os.path.join(vapp, sub))):
            wcopy(f"{VPD}/{sub}/{fn}", os.path.join(vapp, sub, fn), 0o644)
    for fn in ("depends.js", "index.html"):
        wcopy(f"{VPD}/{fn}", os.path.join(vapp, fn), 0o644)
    for fn in ("menu-icons.png", "command-menu-gradient.png", "command-menu-gradient-top.png",
               "palm-menu-button.png"):
        wcopy(f"{VPD}/images/{fn}", os.path.join(vapp, "images", fn), 0o644)
    wcopy(f"{VPD}/appinfo.json", os.path.join(VID, "videoplayer-app/appinfo.json"), 0o644)
    wcopy(f"{SEED}/apps/usr/palm/services/org.webosinternals.tweaks.prefs/"
          "preferences/com.palm.app.videos.json",
          os.path.join(d, "usr/palm/applications/com.palm.app.videos/tweaks/"
                          "com.palm.app.videos.json"), 0o644)
    log("  player under com.palm.app.videoplayer + Tweaks definition staged")

    # 15e) Media TLS: the package's postinst swaps GStreamer's HTTP source on a
    # running device; the image bakes the result. media-pipeline creates
    # "souphttpsrc" BY NAME, so the stock libsoup/GnuTLS plugin must leave the
    # plugin directory -- two plugins offering the name would make the winner
    # registry-order dependent. A flash starts with no registry cache under
    # /var/home, so nothing stale needs dropping. The element links the
    # OpenSSL 1.1 libcurl the browser-tls13 tier put in /usr/lib/ssl11.
    log(f"tier: Media TLS BAKED ({os.path.basename(IPK['media_tls'])})")
    d = ipk_extract_data(IPK["media_tls"], os.path.join(tmp, "media_tls"))
    GST = "usr/lib/gstreamer-0.10"
    if not os.path.lexists(os.path.join(OUT_ROOT, "usr/lib/ssl11/libcurl.so.4")):
        sys.exit("ERROR: Media TLS needs usr/lib/ssl11/libcurl.so.4 (browser-tls13 tier)")
    wcopy(f"{GST}/libgstcurlhttpsrc.so",
          os.path.join(d, "usr/palm/applications/org.webosarchive.media-tls13/files/"
                          "libgstcurlhttpsrc.so"), 0o644)
    if f"./{GST}/libgstsouphttpsrc.so" not in stock_names:
        sys.exit(f"ERROR: no stock {GST}/libgstsouphttpsrc.so to replace")
    removes.append(f"/{GST}/libgstsouphttpsrc.so")
    log(f"  souphttpsrc = libcurl element; stock {GST}/libgstsouphttpsrc.so removed")

    # 15f) Calculator: the stock app is a cryptofs PRELOAD (staged ipk under
    # /usr/palm/ipkgs). Bake the CE build as a ROOTFS app -- where an OTA of the
    # same ipk lands too -- and remove the stock staged ipk so first boot does
    # not install the old 1.0.0 into cryptofs beside it (the maps/catalog
    # pattern).
    log(f"tier: Calculator BAKED ({os.path.basename(IPK['calculator'])})")
    d = ipk_extract_data(IPK["calculator"], os.path.join(tmp, "calculator"))
    calc_baked = bake_tree(d)
    if "usr/palm/applications/com.palm.app.calculator/appinfo.json" not in calc_baked:
        sys.exit(f"ERROR: {os.path.basename(IPK['calculator'])}: payload has no "
                 "usr/palm/applications/com.palm.app.calculator/appinfo.json")
    remove_staged_ipk("com.palm.app.calculator")

    # 15g) Contacts 3.2.0: apps/com.palm.app.contacts via its PatchOrReplace
    # ipk -- the community 3.0.6701 Contacts (which the core-apps replay used
    # to bake straight from its overwrite ipk) plus CE's on-device first
    # launch. Same result as that replay: baked at the rootfs path, stock
    # files the app no longer has removed, and no staged preload left to
    # install beside it.
    log(f"tier: Contacts BAKED ({os.path.basename(IPK['contacts'])})")
    d = ipk_extract_data(IPK["contacts"], os.path.join(tmp, "contacts"))
    ct_baked = bake_tree(d)
    CT_APP = "usr/palm/applications/com.palm.app.contacts"
    if f"{CT_APP}/appinfo.json" not in ct_baked:
        sys.exit(f"ERROR: {os.path.basename(IPK['contacts'])}: payload has no "
                 f"{CT_APP}/appinfo.json")
    n_rm = 0
    for n in sorted(x for x in stock_names if x.startswith(f"./{CT_APP}/")):
        if n[2:] not in ct_baked:
            removes.append(n[1:])
            n_rm += 1
    log(f"  {n_rm} stock Contacts files removed")
    remove_staged_ipk("com.palm.app.contacts")

    log(f"tier: BT gamepad BAKED ({os.path.basename(IPK['bt'])})")
    d = ipk_extract_data(IPK["bt"], os.path.join(tmp, "bt"))
    btf = os.path.join(d, "usr/palm/applications/org.webosarchive.btgamepad/files")
    wcopy("usr/lib/libpmbtgamepad.so", os.path.join(btf, "libpmbtgamepad.so"), 0o644)
    wcopy("etc/udev/rules.d/99-bt-gamepad.rules",
          os.path.join(btf, "99-bt-gamepad.rules"), 0o644)
    # jail_pdk.conf: give PDK apps gamepad nodes inside their jail. The package's
    # own jail-input-block.conf (jailer mknod verbs for event3-9) goes right after
    # `mkdir /dev`, as its postinst does on the Go. Not `mount ro /dev/input`
    # (what 1.1.0 did): that bind-mounts the host's /dev/input into the jail, so
    # deleting a jail directory while it is mounted deletes the device's real
    # input nodes. The user chose the mknod block for the 3.3.0 TouchPad too.
    blk_path = os.path.join(btf, "jail-input-block.conf")
    if not os.path.isfile(blk_path):
        sys.exit(f"ERROR: {os.path.basename(IPK['bt'])}: no jail-input-block.conf "
                 "(1.3.0 or later needed for the mknod jail block)")
    blk = open(blk_path).read()
    if "mknod /dev/input/event3 c 13 67" not in blk or "mount ro" in "\n".join(
            l for l in blk.splitlines() if not l.startswith("#")):
        sys.exit("ERROR: jail-input-block.conf is not the expected mknod block")
    jail = sdata("./etc/jail_pdk.conf").decode()
    if "/dev/input" in jail:
        sys.exit("ERROR: stock jail_pdk.conf already mentions /dev/input")
    # Game ports' postinsts (Commander Keen's, for one) add the bind mount back
    # unless `grep -q "mount ro /dev/input"` already matches. This comment line
    # makes it match, so they leave the file alone; jailer skips comments.
    guard = ("# CE: gamepads come from the mknod block above. Game postinsts check for\n"
             "# the string 'mount ro /dev/input' and skip their edit when they see it here.\n")
    jail = sure_replace(jail, "\nmkdir /dev\n",
                        "\nmkdir /dev\n" + blk.rstrip("\n") + "\n" + guard,
                        "jail_pdk.conf mkdir /dev anchor", count=1)
    w("etc/jail_pdk.conf", jail, 0o644)
    # bluetoothtab: let gamepads/mice HID-connect (3 sed replays)
    btm = sdata(BT_MODEL).decode()
    btm = sure_replace(
        btm, "if( isKeyboard(device.cod)) {",
        "if( isKeyboard(device.cod) || isGamepad(device.cod) || isMouse(device.cod)) {",
        "Bluetooth.js connectHid", count=1)
    btm = sure_replace(
        btm, "if(isKeyboard(this.deviceCoD[payload.address])){",
        "if(isKeyboard(this.deviceCoD[payload.address]) || "
        "isGamepad(this.deviceCoD[payload.address]) || "
        "isMouse(this.deviceCoD[payload.address])){",
        "Bluetooth.js inbound reconnect", count=1)
    w("usr/palm/applications/com.palm.app.bluetoothtab/app/models/Bluetooth.js", btm, 0o644)
    bta = sdata(BT_ASSIST).decode()
    bta = sure_replace(
        bta, '!= "Audio" && device.DEVICETYPE != "Phone" && ',
        '!= "Audio" && device.DEVICETYPE != "Phone" && '
        'device.DEVICETYPE != "Gamepad" && device.DEVICETYPE != "Mouse" && ',
        "bluetooth-assistant.js tap handler", count=1)
    w("usr/palm/applications/com.palm.app.bluetoothtab/app/controllers/"
      "bluetooth-assistant.js", bta, 0o644)
    # upstart: LD_PRELOAD the shim into BluetoothMonitor (+ sysrq off), exactly
    # as the postinst writes it. No backup (re-Doctor to undo).
    w("etc/event.d/bluetooth",
      'description "Palm Bluetooth"\n'
      "\n"
      "start on stopped finish\n"
      "\n"
      "respawn\n"
      "exec /bin/sh -c 'echo 0 > /proc/sys/kernel/sysrq; "
      "export LD_PRELOAD=/usr/lib/libpmbtgamepad.so; "
      "export WEBOS_BT_SHIM_LOG=/var/log/btshim.log; "
      "export WEBOS_BT_SHIM_DUMP=0; "
      "exec /usr/bin/BluetoothMonitor'\n",
      0o644)

    # 16b) Language-aligned patch: notifications-advanced-reset-options.
    # The variants all patch the same system file but carry translated UI
    # strings; the right one depends on the language the USER picks in the
    # firstuse language picker — unknowable at build time. So: apply every
    # variant to the pristine stock file HERE (host `patch`, build fails if any
    # doesn't apply), bake the english result as the rootfs default, ship every
    # language's patched tree under /usr/palm/ce-patches/lang/<lang>/, and let
    # a boot job align the live file with the selected locale (exact language
    # match, else english). A later language change realigns on the next boot.
    log("tier: language-aligned patch (notifications-advanced-reset-options)")
    PATCH_BASE = "org.webosinternals.patches.notifications-advanced-reset-options"
    variants = {}
    for p in glob.glob(os.path.join(POR, PATCH_BASE + "*_*.ipk")):
        rest = os.path.basename(p)[len(PATCH_BASE):]
        if rest.startswith("_"):
            vlang = "en"
        elif rest.startswith("---"):
            vlang = rest[3:].split("_", 1)[0].lower()
        else:
            continue
        # version field only (see _verkey): "3.0.5-9" vs "3.0.5-9.1" sorts
        # wrong on the whole filename
        if vlang not in variants or _natkey(ipk_version(p)) > _natkey(
                ipk_version(variants[vlang])):
            variants[vlang] = p
    if "en" not in variants:
        sys.exit(f"ERROR: no english (no-suffix) {PATCH_BASE} ipk in {POR}")
    diffs = {}
    for vlang, ipk in sorted(variants.items()):
        d = ipk_extract_data(ipk, os.path.join(tmp, f"nap-{vlang}"))
        pd = glob.glob(os.path.join(d, "usr/palm/applications",
                                    PATCH_BASE + "*", "unified_diff.patch"))
        if len(pd) != 1:
            sys.exit(f"ERROR: {os.path.basename(ipk)}: expected exactly one "
                     f"unified_diff.patch, found {len(pd)}")
        diffs[vlang] = open(pd[0]).read()
    targets = sorted({ln[len("+++ b/"):].strip() for txt in diffs.values()
                      for ln in txt.splitlines() if ln.startswith("+++ b/")})
    log(f"  variants: {', '.join(sorted(diffs))}; target(s): "
        + ", ".join("/" + t for t in targets))
    pstock = read_rootfs(ROOTFS_TGZ, exact=["./" + t for t in targets])
    for vlang in sorted(diffs):
        work = os.path.join(tmp, f"nap-apply-{vlang}")
        for t in targets:
            pth = os.path.join(work, t)
            os.makedirs(os.path.dirname(pth), exist_ok=True)
            with open(pth, "wb") as f:
                f.write(pstock["./" + t]["data"])
        r = subprocess.run(["patch", "-p1", "--batch"],
                           input=diffs[vlang].encode(), cwd=work, capture_output=True)
        if r.returncode != 0:
            sys.exit(f"ERROR: {PATCH_BASE} ({vlang}) does not apply to stock:\n"
                     + r.stdout.decode() + r.stderr.decode())
        for t in targets:
            data = open(os.path.join(work, t), "rb").read()
            w(f"usr/palm/ce-patches/lang/{vlang}/{t}", data, 0o644)
            if vlang == "en":
                w(t, data, 0o644)
    lang_job = (
        "# ce-language-patches — webOS CE: keep language-specific patched system files\n"
        "# aligned with the selected locale (exact language match, else english — which\n"
        "# is what the rootfs ships). Runs each boot after first use; no-op when the\n"
        "# files already match. Trees live in /usr/palm/ce-patches/lang/<lang>/.\n"
        "# Also triggers at first-use completion: the OOBE finishes without a reboot,\n"
        "# so the per-boot run happens before the language is even chosen.\n"
        "\n"
        "start on stopped finish\n"
        "start on first-use-finished\n"
        "\n"
        "console none\n"
        "\n"
        "script\n"
        "    [ -f /var/luna/preferences/ran-first-use ] || exit 0\n"
        "    BASE=/usr/palm/ce-patches/lang\n"
        "    [ -d \"$BASE\" ] || exit 0\n"
        "    LCODE=\"\"\n"
        "    i=0\n"
        "    while [ $i -lt 12 ]; do\n"
        "        R=$(luna-send -n 1 palm://com.palm.systemservice/getPreferences '{\"keys\":[\"locale\"]}' 2>/dev/null) || true\n"
        "        LCODE=$(echo \"$R\" | sed -n 's/.*\"languageCode\"[^\"]*\"\\([a-zA-Z]*\\)\".*/\\1/p')\n"
        "        if [ -n \"$LCODE\" ]; then break; fi\n"
        "        sleep 5; i=$((i+1))\n"
        "    done\n"
        "    [ -n \"$LCODE\" ] || exit 0\n"
        "    SRC=\"$BASE/$LCODE\"\n"
        "    if [ ! -d \"$SRC\" ]; then SRC=\"$BASE/en\"; fi\n"
        "    changed=0\n"
        "    cd \"$SRC\"\n"
        "    for f in $(find . -type f); do\n"
        "        rel=${f#./}\n"
        "        if ! cmp -s \"$f\" \"/$rel\"; then\n"
        "            mount -o remount,rw / 2>/dev/null || true\n"
        "            # only claim a change if the copy actually landed: setting\n"
        "            # changed=1 unconditionally restarts LunaSysMgr, and if the\n"
        "            # copy keeps failing the compare keeps differing -- a Luna\n"
        "            # restart loop on every single boot.\n"
        "            if cp \"$f\" \"/$rel\" && cmp -s \"$f\" \"/$rel\"; then\n"
        "                changed=1\n"
        "            else\n"
        "                echo \"$(date 2>/dev/null) FAILED to patch /$rel\" \\\n"
        "                    >> /var/log/ce-language-patches.log 2>/dev/null\n"
        "            fi\n"
        "        fi\n"
        "    done\n"
        "    if [ $changed -eq 1 ]; then\n"
        "        mount -o remount,ro / 2>/dev/null || true\n"
        "        # the UI loaded the old file this boot — one restart picks it up.\n"
        "        # NOT at first-use completion though: LunaSysMgr is already\n"
        "        # respawning out of OOBE right then, and bouncing it into that\n"
        "        # window is how the launcher comes up empty. The per-boot trigger\n"
        "        # picks it up on the next ordinary boot instead.\n"
        "        if [ \"$UPSTART_EVENT\" = \"first-use-finished\" ]; then\n"
        "            echo \"$(date 2>/dev/null) patched at first-use; deferring Luna restart\" \\\n"
        "                >> /var/log/ce-language-patches.log 2>/dev/null\n"
        "        else\n"
        "            stop LunaSysMgr 2>/dev/null || true\n"
        "            start LunaSysMgr 2>/dev/null || true\n"
        "        fi\n"
        "    fi\n"
        "end script\n"
    )
    w("etc/event.d/ce-language-patches", lang_job, 0o644)

    # 17) Media-Internal : ride the stock customization copy_binaries mechanism.
    # com.palm.service.customization runs `cp -r <custo>/copy_binaries/* /` at
    # first boot (this is exactly how HP delivered wallpapers/ringtones — the
    # media partition survives flashes, so a first-boot copy is the only route).
    # sweatshop-hp-topaz (hp.tar) merges its own files into the same tree at
    # the customization stage; distinct filenames coexist.
    log("tier: Media-Internal -> copy_binaries")
    mn = 0
    for dp, _dn, fns in os.walk(MEDIA):
        for fn in fns:
            full = os.path.join(dp, fn)
            rel = os.path.relpath(full, MEDIA)
            wcopy(f"usr/lib/luna/customization/copy_binaries/media/internal/{rel}",
                  full, 0o644)
            mn += 1
    log(f"  {mn} media files staged for first-boot copy to /media/internal")

    # 17b) first-boot tweaks job: default wallpaper + cryptofs de-shadowing.
    # (a) Default wallpaper: the customization payload's customization.json (laid
    # down at the flash custo stage — we can't overlay it) imports and sets the
    # factory wallpaper: 01.jpg from hp.tar, 02.jpg from att.tar. This job seds
    # it to one of OUR wallpapers before com.palm.service.customization consumes
    # it (same early trigger as ce-remove-preloads, which is proven to win that
    # race). Renaming our files can't work: sweatshop extracts its own 01-11.jpg
    # over the same copy_binaries tree AFTER the rootfs lands — which is also why
    # CE's wallpapers are numbered from 12 and never collide with either payload.
    # (b) cryptofs de-shadow: a healthy Doctor flash wipes /media/cryptofs, but a
    # failed wipe (KNOWN-ISSUES #10) leaves it behind, and then a device upgrading
    # from stock/older CE carries a stale cryptofs copy of an app we now bake
    # (seen live: Maps 3.0.1 shadowing baked 4.0.1). Once per
    # flash (/var is wiped by the Doctor, so a /var flag = once), remove the
    # cryptofs copies of the baked ids — dirs, ipkg info files and status
    # stanzas. Plain rm, NEVER `ipkg remove`: those prerms delete shared
    # /usr/bin//usr/share files that our baked install owns.
    wp_dir = os.path.join(MEDIA, "wallpapers")
    wps = sorted(fn for fn in os.listdir(wp_dir)
                 if fn.lower().endswith((".jpg", ".jpeg", ".png"))) if os.path.isdir(wp_dir) else []
    # user-designated default (2026-08-17); falls back to the older
    # default-wallpaper.* convention, then the alphabetically-first image
    DEFAULT_WP_NAME = "28.jpg"   # the moon, from 3.2.0 (was 22.jpg); keep in sync with the file
    default_wp = (DEFAULT_WP_NAME if DEFAULT_WP_NAME in wps else
                  next((f for f in wps if f.lower().startswith("default-wallpaper")),
                       wps[0] if wps else None))
    # DERIVED, never transcribed. The de-shadow pass rm -rf's cryptofs copies of
    # apps this image BAKES, so listing an app that is actually a PRELOAD tells
    # the job to delete the copy the preload just installed.
    #
    # That is not hypothetical: this list was hand-maintained, and when Preware
    # moved from BAKED to PRELOAD (600025) it was removed from the ipkg
    # status-seed list and left here. 600052 only survived on timing -- the
    # sweep ran before Preware's preload install, found nothing, and set its
    # once-per-flash flag. The other way round it deletes Preware on first boot.
    # com.palm.app.maps and com.palm.app.enyo-findapps had already been removed
    # by hand for exactly this reason, which is the tell that a hand-maintained
    # list was the wrong shape.
    #
    # So compute it from what was actually written: baked at
    # usr/palm/applications/<id>, and NOT staged as a preload ipk. Both facts
    # are in the overlay by the time this runs, so the list cannot drift again.
    staged_preload_ids = set()
    ipkgs_dir = os.path.join(OUT_ROOT, "usr/palm/ipkgs")
    if os.path.isdir(ipkgs_dir):
        for entry in os.listdir(ipkgs_dir):
            full = os.path.join(ipkgs_dir, entry)
            if os.path.isdir(full):
                staged_preload_ids.add(entry)
            elif entry.endswith(".ipk"):
                staged_preload_ids.add(entry.split("_")[0])
    apps_dir = os.path.join(OUT_ROOT, "usr/palm/applications")
    baked_ids = set()
    if os.path.isdir(apps_dir):
        for entry in sorted(os.listdir(apps_dir)):
            if os.path.isfile(os.path.join(apps_dir, entry, "appinfo.json")):
                baked_ids.add(entry)
    # The overlay contains ONLY what CE writes, so its application directory is
    # already exactly CE's set -- no stock app appears unless CE touched it. Do
    # not try to narrow this by which helper wrote the files: apps arrive here
    # three different ways (w(), bake_tree(), and the core-apps overwrite
    # replay), and filtering on WROTE alone silently dropped contacts,
    # messaging and backup when this was first written.
    #
    # Patched stock apps belong in the set too. The community accounts/phone
    # builds install to cryptofs when a 3.0.5 user gets them from a feed, so a
    # stale copy shadows CE's baked one exactly as it would for contacts -- and
    # the old hand-maintained list omitted both.
    deshadow_ids = sorted(baked_ids - staged_preload_ids)
    if not deshadow_ids:
        sys.exit("ERROR: de-shadow list came out empty — the derivation is wrong")
    BAKED_APP_IDS = " ".join(deshadow_ids)
    log(f"  de-shadow set ({len(deshadow_ids)} baked, not preloaded): {BAKED_APP_IDS}")
    for pid in sorted(staged_preload_ids & baked_ids):
        log(f"  de-shadow EXCLUDES {pid} (staged as a preload, installs to cryptofs)")
    wp_block = ""
    if default_wp:
        log(f"tier: first-boot tweaks (default wallpaper {default_wp} + cryptofs de-shadow)")
        wp_block = (
            "    CUSTO=/usr/lib/luna/customization/customization.json\n"
            "    # The factory wallpaper name is VARIANT-SPECIFIC: hp.tar's\n"
            "    # customization.json sets 01.jpg, att.tar's sets 02.jpg. Derive it\n"
            "    # from the file rather than hardcoding, or this silently no-ops on\n"
            "    # any payload but the one it was written against.\n"
            "    FACT=\"\"\n"
            "    [ -f \"$CUSTO\" ] && FACT=$(sed -n \'s|.*/media/internal/wallpapers/\\([^\"]*\\)\".*|\\1|p\' \"$CUSTO\" | head -1)\n"
            f"    if [ -n \"$FACT\" ] && [ \"$FACT\" != \"{default_wp}\" ]; then\n"
            "        # ce-remove-preloads fires on this same event and also flips /\n"
            "        # rw->ro; take the shared lock so neither remounts under the other.\n"
            "        L=/tmp/.ce-rootfs-rw.lock\n"
            "        n=0\n"
            "        while ! mkdir $L 2>/dev/null && [ $n -lt 60 ]; do sleep 1; n=$((n+1)); done\n"
            "        mount -o remount,rw / 2>/dev/null || true\n"
            f"        sed -i \"s|/$FACT|/{default_wp}|g; s|\\\"$FACT\\\"|\\\"{default_wp}\\\"|g\" \"$CUSTO\"\n"
            "        mount -o remount,ro / 2>/dev/null || true\n"
            "        rmdir $L 2>/dev/null || true\n"
            f"        grep -q '{default_wp}' \"$CUSTO\" \\\n"
            "            || echo \"$(date 2>/dev/null) FAILED to patch customization.json\" \\\n"
            "                 >> /var/log/ce-firstboot-tweaks.log 2>/dev/null\n"
            "    fi\n")
    else:
        log("tier: first-boot tweaks (cryptofs de-shadow; no wallpapers found)")
    tweaks_job = (
        "# ce-firstboot-tweaks — webOS CE: (a) point the default-wallpaper entries in\n"
        "# the customization payload's customization.json at a CE wallpaper before the\n"
        "# customization service runs them; (b) once per flash, drop stale /media/cryptofs copies of\n"
        "# apps this image bakes into the rootfs (a healthy flash wipes cryptofs, but a\n"
        "# failed wipe leaves stale copies, and a stale copy shadows the baked app).\n"
        "#\n"
        "# (a) must stay EARLY and has no cryptofs dependency — the customization\n"
        "# service reads that file on this same boot. (b) writes to cryptofs, which\n"
        "# is mounted ~100s before it accepts writes on a fresh flash: this job fires\n"
        "# on `stopped configurator`, which happens inside that window (seen live on\n"
        "# 600011: flag written at 18:29, cryptofs not writable until ~18:30). Every\n"
        "# rm would then fail silently and the flag would be set anyway, leaving a\n"
        "# previous install's Preware/Govnah/core-app copies shadowing the baked ones\n"
        "# forever — and with a no-reboot OOBE there is no second boot to repair it.\n"
        "# So (b) waits for a real write, verifies each removal, and only flags when\n"
        "# the store is clean. See ce-cryptofs-seed for the same pattern.\n"
        "\n"
        "start on stopped configurator\n"
        "start on first-use-finished\n"
        "\n"
        "console none\n"
        "\n"
        "script\n"
        + wp_block +
        # CE's launcher layout into the customization path (bake_launcher_layout).
        # Every boot, before the once-per-flash flag: a Full Erase rebuilds the
        # launcher from this file, and the copy is a no-op once it matches.
        "    CL=/usr/lib/luna/customization/default-launcher-page-layout.json\n"
        "    if [ -f /etc/palm/default-launcher-page-layout.json ] && \\\n"
        "       ! cmp -s /etc/palm/default-launcher-page-layout.json \"$CL\"; then\n"
        "        L=/tmp/.ce-rootfs-rw.lock\n"
        "        n=0\n"
        "        while ! mkdir $L 2>/dev/null && [ $n -lt 60 ]; do sleep 1; n=$((n+1)); done\n"
        "        mount -o remount,rw / 2>/dev/null || true\n"
        "        cp /etc/palm/default-launcher-page-layout.json \"$CL\" 2>/dev/null || true\n"
        "        sync\n"
        "        mount -o remount,ro / 2>/dev/null || true\n"
        "        rmdir $L 2>/dev/null || true\n"
        "        cmp -s /etc/palm/default-launcher-page-layout.json \"$CL\" \\\n"
        "            && echo \"$(date 2>/dev/null) CE launcher layout placed in the customization path\" \\\n"
        "                 >> /var/log/ce-firstboot-tweaks.log 2>/dev/null \\\n"
        "            || echo \"$(date 2>/dev/null) FAILED to place the CE launcher layout\" \\\n"
        "                 >> /var/log/ce-firstboot-tweaks.log 2>/dev/null\n"
        "    fi\n"
        "    FLAG=/var/luna/preferences/ce-cryptofs-deshadowed\n"
        "    LOG=/var/log/ce-firstboot-tweaks.log\n"
        "    log() { echo \"$(date 2>/dev/null) $*\" >> \"$LOG\" 2>/dev/null; }\n"
        "    APPS=/media/cryptofs/apps\n"
        "    # Once per flash, and it MUST stay that way: after this runs, the user\n"
        "    # is free to install or update these apps from a feed, and those land in\n"
        "    # exactly the cryptofs paths swept below — a per-boot sweep would delete\n"
        "    # the user's own Preware/Govnah updates on every reboot. What changed is\n"
        "    # WHEN the flag is set: only after the sweep is verified, so a run that\n"
        "    # finds cryptofs unwritable does not burn the one chance and leave a\n"
        "    # previous install shadowing the baked apps forever.\n"
        "    if [ -f \"$FLAG\" ]; then exit 0; fi\n"
        "    i=0\n"
        "    while [ $i -lt 60 ]; do\n"
        "        grep -q \" /media/cryptofs \" /proc/mounts && \\\n"
        "           mkdir -p /media/cryptofs/.ce-deshadow-probe 2>/dev/null && \\\n"
        "           touch /media/cryptofs/.ce-deshadow-probe/w 2>/dev/null && break\n"
        "        sleep 5\n"
        "        i=$((i+1))\n"
        "    done\n"
        "    rm -rf /media/cryptofs/.ce-deshadow-probe 2>/dev/null\n"
        "    if [ $i -ge 60 ]; then\n"
        "        log \"cryptofs not writable -- deshadow deferred to the next trigger\"\n"
        "        exit 0\n"
        "    fi\n"
        "    left=0\n"
        "    found=0\n"
        f"    for app in {BAKED_APP_IDS}; do\n"
        "        [ -d \"$APPS/usr/palm/applications/$app\" ] || continue\n"
        "        found=$((found+1))\n"
        "        rm -rf \"$APPS/usr/palm/applications/$app\"\n"
        # a stale cryptofs SERVICE is worse than a stale app dir: the roles
        # LunaSysMgr generated for it claim the same bus name the baked
        # image now claims statically, and ls-hubd drops both on a clash.
        "        rm -rf \"$APPS/usr/palm/services/$app.service\"\n"
        "        rm -rf \"$APPS/usr/palm/packages/$app\"\n"
        "        rm -f \"$APPS/usr/lib/ipkg/info/$app\".*\n"
        "        [ -f \"$APPS/usr/lib/ipkg/status\" ] && sed -i \"/^Package: $app\\$/,/^\\$/d\" \"$APPS/usr/lib/ipkg/status\" || true\n"
        "        if [ -d \"$APPS/usr/palm/applications/$app\" ]; then\n"
        "            log \"FAILED to deshadow $app -- it still shadows the baked app\"\n"
        "            left=$((left+1))\n"
        "        else\n"
        "            log \"deshadowed stale $app\"\n"
        "        fi\n"
        "    done\n"
        "    if [ $left -eq 0 ]; then\n"
        "        log \"deshadow verified clean ($found stale copy(ies) removed)\"\n"
        "        mkdir -p /var/luna/preferences && touch \"$FLAG\"\n"
        "    else\n"
        "        log \"$left stale copy(ies) remain -- NOT flagging, will retry\"\n"
        "    fi\n"
        "end script\n"
    )
    w("etc/event.d/ce-firstboot-tweaks", tweaks_job, 0o644)

    # 17c) The staged customization media STAYS on the rootfs, as on stock.
    # 600028 to 600114 had a ce-reclaim-customization-media job that deleted
    # copy_binaries/media/internal once it had been copied (+28 MB free). That
    # assumed the customization service never copies again. A Full Erase wipes
    # /media/internal AND /var, so the service does copy again, from a directory
    # the job had emptied: no ringtones, no wallpapers, and SystemRestore, unable
    # to find the default ringtone (copy_binaries/.../Pre.mp3), never writes its
    # token and resets the wallpaper on every boot (issue #14). The rootfs is the
    # only copy a Full Erase cannot touch. The OTA payload puts it back on a
    # device that reclaimed it (build/ota/make-payload.py, CUSTOMIZATION_MEDIA).

    # 17c) default wallpaper, the DEFINITIVE path. The customization.json sed
    # above races the customization service (both fire on `stopped
    # configurator`, upstart order between them is undefined — the race was
    # LOST on a real flash). This job wins regardless: on the first boot AFTER
    # first use (custo's nonloc pass long done), if the wallpaper pref is still
    # the factory one, import ours and set it via the same systemservice calls
    # customization.json uses. One-shot per flash; a user-chosen wallpaper
    # (anything but the factory name) is never touched. luna-send calls use the
    # background+kill pattern — luna-send -n 1 blocks forever if the service
    # never answers.
    if default_wp:
        wp_pref = (f'{{"wallpaper":{{"wallpaperName":"{default_wp}",'
                   f'"wallpaperFile":"/media/internal/.wallpapers/{default_wp}",'
                   f'"wallpaperThumbFile":"/media/internal/.wallpapers/thumbs/{default_wp}"}}}}')
        wp_job = (
            "# ce-default-wallpaper — webOS CE: make the CE wallpaper the out-of-box\n"
            "# default. Only replaces the factory wallpaper (01.jpg on hp.tar, 02.jpg on\n"
            "# att.tar, read from customization.json); any user choice is left alone.\n"
            "# Triggers BOTH per boot and at first-use completion: the OOBE finishes\n"
            "# without a reboot (markFirstUseDone + LunaSysMgr respawn), so a job that\n"
            "# only ran on 'stopped finish' fired before first use and then never again\n"
            "# (seen live: factory wallpaper survived a whole no-reboot flash).\n"
            "#\n"
            "# The flag is set ONLY after re-reading the preference and seeing the CE\n"
            "# wallpaper actually stick. It used to be set unconditionally, outside the\n"
            "# `if`, with both luna-send replies discarded — so an import that failed\n"
            "# (or simply had not finished: lsq hard-kills the call after 4s, and the\n"
            "# customization pass that copies the wallpaper into /media/internal runs\n"
            "# CONCURRENTLY with this job's first-use-finished run) left the pref\n"
            "# pointing at a file that was never imported, permanently, with no second\n"
            "# boot to repair it. Also wait for the source file to exist before trying.\n"
            "# Third trigger: `started LunaSysMgr` — the first-use-finished emit is\n"
            "# fire-and-forget from a process calling exit(0), so it can be lost.\n"
            "\n"
            "start on stopped finish\n"
            "start on first-use-finished\n"
            "start on started LunaSysMgr\n"
            "\n"
            "console none\n"
            "\n"
            "script\n"
            "    [ -f /var/luna/preferences/ran-first-use ] || exit 0\n"
            "    FLAG=/var/luna/preferences/ce-default-wallpaper\n"
            "    LOG=/var/log/ce-default-wallpaper.log\n"
            "    log() { echo \"$(date 2>/dev/null) $*\" >> \"$LOG\" 2>/dev/null; }\n"
            "    if [ -f \"$FLAG\" ]; then exit 0; fi\n"
            "    lsq() {\n"
            "        luna-send -n 1 \"$1\" \"$2\" > /tmp/ce-wp.out 2>/dev/null &\n"
            "        P=$!\n"
            "        sleep 4\n"
            "        kill $P 2>/dev/null || true\n"
            "        cat /tmp/ce-wp.out 2>/dev/null || true\n"
            "    }\n"
            "    R=\"\"\n"
            "    i=0\n"
            "    while [ $i -lt 30 ]; do\n"
            "        R=$(lsq palm://com.palm.systemservice/getPreferences '{\"keys\":[\"wallpaper\"]}')\n"
            "        if echo \"$R\" | grep -q wallpaperName; then break; fi\n"
            "        sleep 4; i=$((i+1))\n"
            "    done\n"
            "    rm -f /tmp/ce-wp.out\n"
            "    if ! echo \"$R\" | grep -q wallpaperName; then\n"
            "        log \"systemservice never answered -- retrying on the next trigger\"\n"
            "        exit 0\n"
            "    fi\n"
            f"    if echo \"$R\" | grep -q \'\"{default_wp}\"\'; then\n"
            f"        log \"wallpaper is already {default_wp} -- nothing to do\"\n"
            "        mkdir -p /var/luna/preferences && touch \"$FLAG\"\n"
            "        exit 0\n"
            "    fi\n"
            "    # Still at the FACTORY default? That name is variant-specific (hp.tar\n"
            "    # 01.jpg, att.tar 02.jpg), so read it from the customization payload\n"
            "    # instead of hardcoding one. ce-firstboot-tweaks may already have\n"
            "    # rewritten that file to ours, which the branch above has covered.\n"
            "    FACT=$(sed -n \'s|.*/media/internal/wallpapers/\\([^\"]*\\)\".*|\\1|p\' /usr/lib/luna/customization/customization.json 2>/dev/null | head -1)\n"
            "    [ -n \"$FACT\" ] || FACT=01.jpg\n"
            "    if ! echo \"$R\" | grep -q \"\\\"$FACT\\\"\"; then\n"
            "        # not the factory default: the user chose their own. Leave it\n"
            "        # alone and stop asking.\n"
            "        log \"wallpaper is not the factory $FACT -- leaving it alone\"\n"
            "        mkdir -p /var/luna/preferences && touch \"$FLAG\"\n"
            "        exit 0\n"
            "    fi\n"
            f"    SRC=/media/internal/wallpapers/{default_wp}\n"
            "    i=0\n"
            "    while [ ! -f \"$SRC\" ] && [ $i -lt 30 ]; do sleep 4; i=$((i+1)); done\n"
            "    if [ ! -f \"$SRC\" ]; then\n"
            "        log \"$SRC not present yet -- retrying on the next trigger\"\n"
            "        exit 0\n"
            "    fi\n"
            f"    lsq palm://com.palm.systemservice/wallpaper/importWallpaper '{{\"target\":\"/media/internal/wallpapers/{default_wp}\",\"scale\":1.0}}' >/dev/null\n"
            f"    lsq palm://com.palm.systemservice/setPreferences '{wp_pref}' >/dev/null\n"
            "    # verify it actually took before claiming the job is done\n"
            "    V=$(lsq palm://com.palm.systemservice/getPreferences '{\"keys\":[\"wallpaper\"]}')\n"
            "    rm -f /tmp/ce-wp.out\n"
            f"    if echo \"$V\" | grep -q '\"{default_wp}\"'; then\n"
            f"        log \"default wallpaper set to {default_wp}\"\n"
            "        mkdir -p /var/luna/preferences && touch \"$FLAG\"\n"
            "    else\n"
            f"        log \"wallpaper did NOT stick (pref: $V) -- NOT flagging, will retry\"\n"
            "    fi\n"
            "end script\n"
        )
        w("etc/event.d/ce-default-wallpaper", wp_job, 0o644)

    # 18) drop HP preloads we don't ship (Kindle, Facebook, YouTube).
    # These aren't in this (webOS.tar) rootfs at build time — sweatshop-hp-topaz
    # (hp.tar) stages them as customization ipks under /usr/lib/luna/customization/
    # apps, and com.palm.service.customization installs them to /media/cryptofs/apps
    # on first boot (postFirstUseInstall). We can't remove them via the overlay;
    # instead ship an early upstart job that deletes the staged ipks before the
    # customization service can install them (runs on `stopped configurator`,
    # strictly before LunaSysMgr/LunaReady/customization), and self-heals any
    # cryptofs copy already placed by an earlier flash/boot, with the same
    # wait-for-write/verify/flag/first-use-finished-retry pattern as
    # ce-cryptofs-seed and ce-firstboot-tweaks (see the job's own comment).
    # Editing hp.tar is avoided (Doctor approval hashes).
    log("tier: remove HP preloads (kindle / enyo-facebook / youtube)")
    preload_job = (
        "# ce-remove-preloads — webOS CE: HP preloads we don't ship.\n"
        "# Staged by the sweatshop customization ipk (hp AND att stage the same three)\n"
        "# into /usr/lib/luna/customization/apps and\n"
        "# installed to /media/cryptofs/apps on first boot by com.palm.service.customization.\n"
        "# Delete the staged ipks before that install runs; also clear any cryptofs copy\n"
        "# already placed by an earlier flash/boot (left behind if the flash's wipe failed).\n"
        "#\n"
        "# Two different timing needs, same shape ce-cryptofs-seed/ce-firstboot-tweaks\n"
        "# already had to learn the hard way. The staged-ipk removal must WIN A RACE\n"
        "# against the customization service, so it runs immediately, every trigger,\n"
        "# unconditionally (rm -f is idempotent -- re-running it once already clean\n"
        "# costs nothing). The cryptofs cleanup hits the SAME mounted-but-not-yet-\n"
        "# writable window documented on those jobs (cryptofs appears in /proc/mounts\n"
        "# ~100s before it accepts writes on a fresh flash), so unlike the staged-ipk\n"
        "# half it gets its own wait-for-write / verify / once-per-flash flag, plus a\n"
        "# second chance at first-use-finished in case the first attempt lost that race\n"
        "# (this job used to fire only on `stopped configurator`, inside that window,\n"
        "# with no retry and no verification -- flagged but never fixed after 600011).\n"
        "\n"
        "start on stopped configurator\n"
        "start on first-use-finished\n"
        "\n"
        "console none\n"
        "\n"
        "script\n"
        "    LOG=/var/log/ce-remove-preloads.log\n"
        "    log() { echo \"$(date 2>/dev/null) $*\" >> \"$LOG\" 2>/dev/null; }\n"
        "    PRELOADS=\"com.palm.app.kindle com.palm.app.enyo-facebook com.palm.app.youtube\"\n"
        "\n"
        "    # (a) staged ipks: must beat com.palm.service.customization, so no waiting.\n"
        "    # ce-firstboot-tweaks fires on this SAME event and also remounts / rw, then\n"
        "    # back to ro. Interleaved, one job flips the filesystem read-only while the\n"
        "    # other is still deleting -- and a surviving preload ipk gets installed.\n"
        "    # mkdir is atomic, so use it as a spinlock.\n"
        "    L=/tmp/.ce-rootfs-rw.lock\n"
        "    n=0\n"
        "    while ! mkdir $L 2>/dev/null && [ $n -lt 60 ]; do sleep 1; n=$((n+1)); done\n"
        "    mount -o remount,rw / 2>/dev/null || true\n"
        "    for app in $PRELOADS; do\n"
        "        rm -f /usr/lib/luna/customization/apps/${app}_*.ipk\n"
        "        ls /usr/lib/luna/customization/apps/${app}_*.ipk >/dev/null 2>&1 && \\\n"
        "            log \"FAILED to remove staged $app\"\n"
        "    done\n"
        "    mount -o remount,ro / 2>/dev/null || true\n"
        "    rmdir $L 2>/dev/null || true\n"
        "\n"
        "    # (b) cryptofs copy from a prior flash/boot: once per flash, verified.\n"
        "    FLAG=/var/luna/preferences/ce-preloads-deshadowed\n"
        "    if [ -f \"$FLAG\" ]; then exit 0; fi\n"
        "    i=0\n"
        "    while [ $i -lt 60 ]; do\n"
        "        grep -q \" /media/cryptofs \" /proc/mounts && \\\n"
        "           mkdir -p /media/cryptofs/.ce-preload-probe 2>/dev/null && \\\n"
        "           touch /media/cryptofs/.ce-preload-probe/w 2>/dev/null && break\n"
        "        sleep 5\n"
        "        i=$((i+1))\n"
        "    done\n"
        "    rm -rf /media/cryptofs/.ce-preload-probe 2>/dev/null\n"
        "    if [ $i -ge 60 ]; then\n"
        "        log \"cryptofs not writable -- preload deshadow deferred to the next trigger\"\n"
        "        exit 0\n"
        "    fi\n"
        "    left=0\n"
        "    found=0\n"
        "    for app in $PRELOADS; do\n"
        "        [ -d \"/media/cryptofs/apps/usr/palm/applications/$app\" ] || continue\n"
        "        found=$((found+1))\n"
        "        rm -rf \"/media/cryptofs/apps/usr/palm/applications/$app\"\n"
        "        if [ -d \"/media/cryptofs/apps/usr/palm/applications/$app\" ]; then\n"
        "            log \"FAILED to deshadow cryptofs copy of $app\"\n"
        "            left=$((left+1))\n"
        "        else\n"
        "            log \"deshadowed stale cryptofs copy of $app\"\n"
        "        fi\n"
        "    done\n"
        "    if [ $left -eq 0 ]; then\n"
        "        log \"preload deshadow verified clean ($found stale copy(ies) removed)\"\n"
        "        mkdir -p /var/luna/preferences && touch \"$FLAG\"\n"
        "    else\n"
        "        log \"$left stale preload copy(ies) remain -- NOT flagging, will retry\"\n"
        "    fi\n"
        "end script\n"
    )
    w("etc/event.d/ce-remove-preloads", preload_job, 0o644)

    # 19) Version string : Device Info shows com.palm.properties.version, sourced
    # from /etc/palm-build-info PRODUCT_VERSION_STRING. BUILDNAME stays
    # Nova-HP-Topaz (the OTA fingerprint's model gate keys on it).
    log(f"tier: version string -> webOS CE {CE_VERSION}")
    bi = sdata("./etc/palm-build-info").decode()
    bi2 = re.sub(r'^PRODUCT_VERSION_STRING=.*$',
                 f'PRODUCT_VERSION_STRING=webOS CE {CE_VERSION}', bi, count=1, flags=re.M)
    if bi2 == bi:
        sys.exit("ERROR: PRODUCT_VERSION_STRING not found in /etc/palm-build-info")
    # BUILDTIME = when this image was baked (stock still said 20111221110520).
    # BUILDMARK = monotonically increasing per-build counter, persisted in
    # build/full-ce/BUILDMARK (tracked in git). CE marks start at 600000 for a
    # clear separation from the legacy HP marks (stock: 528667).
    # The counter file is NOT written here: it lands with the manifest, after
    # verify_generated_sources(), so a bake that fails past this point neither
    # burns a mark nor leaves a tracked file modified.
    mark_file = os.path.join(HERE, "BUILDMARK")
    prev = int(open(mark_file).read().strip()) if os.path.exists(mark_file) else 599999
    mark = max(prev + 1, MARK_FLOOR.get(CE_VERSION, 0))
    bi2 = re.sub(r'^BUILDTIME=.*$', f'BUILDTIME={buildtime}', bi2, count=1, flags=re.M)
    bi2 = re.sub(r'^BUILDMARK=.*$', f'BUILDMARK={mark}', bi2, count=1, flags=re.M)
    if f"BUILDMARK={mark}" not in bi2 or f"BUILDTIME={buildtime}" not in bi2:
        sys.exit("ERROR: BUILDTIME/BUILDMARK not found in /etc/palm-build-info")
    log(f"  BUILDTIME={buildtime} BUILDMARK={mark}")
    w("etc/palm-build-info", bi2, 0o644)

    # Expose the mark on the bus as com.palm.properties.buildMark. libluna-prefs
    # serves com.palm.properties.<name> for every file in /etc/prefs/properties
    # (that is where stock's GMFLAG, machineName, productClass … come from), so
    # a one-line file is the whole mechanism — no binary patch, no new service.
    # Device Info's Build row reads it (tier 11b); BUILDNUMBER stays stock.
    # NO trailing newline: libluna-prefs fgets() the file and hands back what it
    # read, and every stock file in that directory ends without one.
    w("etc/prefs/properties/buildMark", f"{mark}", 0o644)

    # Same mechanism for the build DATE, which the About scene shows. Sliced out
    # of BUILDTIME rather than re-read from the clock, so the property and
    # /etc/palm-build-info can never disagree.
    builddate = f"{buildtime[0:4]}-{buildtime[4:6]}-{buildtime[6:8]}"
    w("etc/prefs/properties/buildDate", builddate, 0o644)
    log(f"  properties: buildMark={mark} buildDate={builddate}")

    # 19b) Version-prefix binary patch. Four native binaries derive the bare
    # version number from com.palm.properties.version by finding a hardcoded
    # prefix and stripping its length: "Palm webOS " (11) or "HP webOS " (9).
    # LunaSysMgr's DeviceInfo feeds the result to every Mojo/Enyo app as
    # PalmSystem.deviceInfo platformVersion{,Major,Minor,Dot}; libWebKitLuna
    # builds the browser UA from it; media-pipeline/mediaserver build the media
    # UA. "webOS CE 3.1.0" matches neither prefix (apps would see the raw
    # string / major 0), so swap the 9-byte literal for the same-length
    # "webOS CE " — substr(9) then yields "3.1.0", exactly like stock "3.0.5".
    log('tier: version-prefix patch ("HP webOS " -> "webOS CE ") in 4 binaries')

    def patch_version_prefix(relpath, data, mode):
        n = data.count(b"HP webOS ")
        if n != 1:
            sys.exit(f"ERROR: expected exactly one 'HP webOS ' in {relpath}, found {n}")
        w(relpath, data.replace(b"HP webOS ", b"webOS CE "), mode)

    # already-baked overlay binaries: LunaCE (tier 7) + the media-pipeline
    # wrapper's exec target (tier 4b)
    for rel in ("usr/bin/LunaSysMgr", "usr/bin/media-pipeline.real"):
        patch_version_prefix(rel, open(os.path.join(OUT_ROOT, rel), "rb").read(), 0o755)
    # stock binaries not otherwise touched
    patch_version_prefix("usr/bin/mediaserver", sdata("./usr/bin/mediaserver"), 0o755)
    # libWebKitLuna also gets the synergy webkit-webm-mime byte patch (its MIME
    # table's sole "video/x-ms-wmv" entry becomes "video/webm", NUL-padded to
    # the same length) — done here so the file is written exactly once.
    wk = sdata("./usr/lib/libWebKitLuna.so")
    if wk.count(b"video/x-ms-wmv") != 1:
        sys.exit("ERROR: expected exactly one 'video/x-ms-wmv' in libWebKitLuna.so")
    wk = wk.replace(b"video/x-ms-wmv", b"video/webm\x00\x00\x00\x00", 1)
    # ... and a fifth fallback font (Docs/EMOJI-FONT.md §4): a code cave in
    # PGFallbackFonts::init loads /usr/share/fonts/CE-Emoji.ttf after the four CJK
    # fonts, so the 170 BMP emoji render in every web view. The patcher refuses any
    # input but the exact bytes it was written against (this tier's output).
    if wk.count(b"HP webOS ") != 1:
        sys.exit("ERROR: expected exactly one 'HP webOS ' in usr/lib/libWebKitLuna.so")
    wk = wk.replace(b"HP webOS ", b"webOS CE ")
    sys.path.insert(0, os.path.join(HERE, "emoji-font"))
    import webkit_fallback_patch
    try:
        wk = webkit_fallback_patch.patch(wk)
    except ValueError as e:
        sys.exit(f"ERROR: libWebKitLuna emoji fallback patch: {e}")
    # es-lower's stylesheet hook (packages/es-lower/shim/eslshim.cc) patches
    # CSSParser::parseSheet at load, and only if the bytes at its offsets are the
    # ones it was written against; anything else and CSS lowering quietly stays
    # off. Check the library this bake ships against the shim's own constants.
    shim_src = open(os.path.join(PROJ, "packages/es-lower/shim/eslshim.cc")).read()
    offs = dict((k, int(v, 16)) for k, v in re.findall(
        r"(OFF_PARSESHEET|OFF_FROMUTF8|OFF_BASEURL|OFF_USERAGENT|OFF_DIDCLEAR|OFF_EXECSCRIPT|OFF_ISMAINFRAME) = (0x[0-9a-f]+)", shim_src))
    want = [("OFF_PARSESHEET", 0, 0xe92d41f0), ("OFF_PARSESHEET", 1, 0xe59f50cc),
            ("OFF_FROMUTF8", 0, 0xe92d40f0), ("OFF_BASEURL", 2, 0xe1a00001),
            ("OFF_USERAGENT", 0, 0xe92d4ff0), ("OFF_USERAGENT", 1, 0xe24dd094),
            ("OFF_DIDCLEAR", 0, 0xe92d4070), ("OFF_DIDCLEAR", 1, 0xe1a04000),
            ("OFF_EXECSCRIPT", 0, 0xe3530000), ("OFF_EXECSCRIPT", 1, 0xe92d4ff0),
            ("OFF_ISMAINFRAME", 2, 0xe3500000)]
    for k, i, insn in want:
        if k not in offs:
            sys.exit(f"ERROR: es-lower: {k} not found in eslshim.cc")
        got = struct.unpack_from("<I", wk, offs[k] + 4 * i)[0]
        if got != insn:
            sys.exit(f"ERROR: es-lower: libWebKitLuna {k}+{4 * i} is {got:08x}, the shim "
                     f"expects {insn:08x}: update the offsets in eslshim.cc")
    w("usr/lib/libWebKitLuna.so", wk, 0o555)
    emoji_dir = os.path.join(HERE, "emoji-font")
    font = open(os.path.join(emoji_dir, "CE-Emoji.ttf"), "rb").read()
    if hashlib.md5(font).hexdigest() != CE_EMOJI_FONT_MD5:
        sys.exit("ERROR: build/full-ce/emoji-font/CE-Emoji.ttf is not the tested font")
    w("usr/share/fonts/CE-Emoji.ttf", font, 0o644)
    w("usr/share/fonts/CE-Emoji-OFL.txt", open(os.path.join(emoji_dir, "OFL.txt"), "rb").read(), 0o644)

    # 19c) CE platform tweaks (the 2026-08-17 hitlist)
    log("tier: CE platform tweaks")

    # (a) Connectivity check: PmNetConfigManager's NwHealthCheckSession probes
    # a compiled-in rotating URL list (google/developer.palm/yahoo/hp/bing/
    # hpwebos/compaq) and inspects the fetched page (HTML <title>, WISPr tags)
    # to set wifi.onInternet — "captivePortal" is what makes the UI demand a
    # hotspot login. The HP-era entries are dead or parked, producing spurious
    # captive verdicts. Byte-patch them to live community hosts; each
    # replacement must fit the original string slot (string + its trailing
    # NULs), shorter is fine (NUL-terminated).
    def patch_cstring(data, old, new, what):
        ob = old.encode()
        if data.count(ob) != 1:
            sys.exit(f"ERROR: {what}: expected exactly one {old!r}")
        idx = data.index(ob)
        slot = len(ob)
        while data[idx + slot] == 0:
            slot += 1
        if len(new) + 1 > slot:
            sys.exit(f"ERROR: {what}: {new!r} ({len(new)}) does not fit slot ({slot - 1})")
        return data[:idx] + new.encode() + b"\x00" * (slot - len(new)) + data[idx + slot:]

    ncm = sdata("./usr/bin/PmNetConfigManager")
    for old, new in (("http://developer.palm.com", "http://www.webosarchive.org"),
                     ("http://www.hpwebos.com",    "http://webosarchive.org"),
                     ("http://www.compaq.com",     "http://ipkg.preware.net"),
                     # The probe sends no User-Agent: yahoo answers 429 and hp.com a body-less
                     # 302, so neither has a <title>. They sit side by side in the rotation and
                     # a check that gets two title-less answers says captivePortal (issue #15).
                     # example.com is reserved by RFC 2606; info.cern.ch is the first website.
                     ("http://www.yahoo.com",      "http://www.example.com"),
                     ("http://www.hp.com",         "http://info.cern.ch")):
        ncm = patch_cstring(ncm, old, new, "connectivity URL")
        log(f"  connectivity probe {old} -> {new}")
    w("usr/bin/PmNetConfigManager", ncm, 0o755)
    # the captive-portal LOGIN UI's initial page (enyo captiveportal lib) —
    # it loads this URL in its webview to surface the portal's redirect
    cpc = sdata("./usr/palm/frameworks/enyo/0.10/framework/lib/captiveportal/"
                "CaptivePortalControl.js").decode()
    cpc = sure_replace(cpc, 'urlToGoTo : "http://www.hpwebos.com/",',
                       'urlToGoTo : "http://www.webosarchive.org/",',
                       "captiveportal urlToGoTo", count=1)
    # password Show/Hide in the portal's login form (Enyo patch 0018, ENYO_REVEAL_FILES)
    cpc = sure_replace(cpc,
                       'name : "passwordInput",\n                        kind : "PasswordInput",\n',
                       'name : "passwordInput",\n                        kind : "PasswordInput",\n'
                       '                        revealable : true,\n',
                       "captiveportal password revealable", count=1)
    w("usr/palm/frameworks/enyo/0.10/framework/lib/captiveportal/CaptivePortalControl.js",
      cpc, 0o644)
    # the rest of patch 0018: PasswordInput itself, its style and strings, and the
    # Wi-Fi join and device-passcode dialogs
    log("tier: password Show/Hide (Enyo PasswordInput revealable)")
    for rel in ENYO_REVEAL_FILES:
        src = os.path.join(SYSTEM, rel)
        data = open(src, "rb").read()
        want = b"PasswordInput.css" if rel.endswith("depends.js") else b"revealable"
        if rel.endswith(".js") and want not in data:
            sys.exit(f"ERROR: system/{rel} does not carry the Show/Hide change")
        wcopy(rel, src, 0o644)

    # (b) Preware as the .ipk handler — registered AT RUNTIME, deliberately NOT
    # seeded into /usr/palm/command-resource-handlers.json.
    #
    # A static entry there CANNOT work, and worse, it permanently blocks the fix.
    # Proven on hardware (600033):
    #   * MimeSystem::populateFromJson always registers static entries with
    #     streamable=FALSE — the flag is not honoured from that file. Setting
    #     "streamable": true there, or omitting it, both still yield
    #     canStream:false after a Luna restart.
    #   * The browser only hands an http/https URL to the handler app when
    #     canStream is TRUE. com.palm.app.browser BrowserApp.js gotResourceInfo:
    #         appIdByExtension == self      -> download
    #         else if canStream             -> openResourceWithApp(handler, uri)
    #         else if scheme not http/s/ftp -> openResource(uri)
    #         else                          -> download
    #     So with streamable=false a .ipk link just downloads. That was the bug.
    #   * Tapping "Open" on the downloaded file cannot rescue it either:
    #     servicecallback_open refuses .ipk unless the CALLER is in a hardcoded
    #     whitelist — ApplicationManager::isTrustedInstallerApp accepts only
    #     com.palm.app.{findapps,firstuse,updates}. The browser is not in it.
    #   * The static entry also PERSISTS into /var/usr/palm/...-active.json and
    #     then DEDUPES any later addResourceHandler call, so it silently defeats
    #     Preware's own prompt-and-register too.
    #
    # Preware registers via palm://com.palm.applicationManager/addResourceHandler
    # with {extension, mimeType, appId} and no streamable key (models/
    # resourceHandler.js add(); ipkgservice passes the payload straight through).
    # That service defaults streamable to TRUE, which is what makes the handoff
    # work. So we do exactly that, once per flash, from a first-boot job.
    crh = json.loads(sdata("./usr/palm/command-resource-handlers.json"))
    if any(e.get("extn") == "ipk" for e in crh["resources"]):
        sys.exit("ERROR: base command-resource-handlers.json already has an ipk entry")
    log("  .ipk handler NOT seeded statically (see ce-register-ipk-handler)")

    # The registration job. Verify-then-flag, per the house rule: only mark it
    # done once getResourceInfo actually reports Preware AND canStream:true.
    w("etc/event.d/ce-register-ipk-handler",
      "# ce-register-ipk-handler — webOS CE: make Preware the .ipk handler the\n"
      "# way Preware itself would, at RUNTIME. A static entry in\n"
      "# /usr/palm/command-resource-handlers.json is registered non-streamable,\n"
      "# and the browser only hands a .ipk URL to the handler when canStream is\n"
      "# true — so a static seed makes browser .ipk links download instead of\n"
      "# opening Preware, and permanently dedupes the runtime call that would\n"
      "# have fixed it. See bake.py (b) for the full trace.\n"
      "\n"
      "# Boot trigger too: first-use-finished is emitted once, at the end of first\n"
      "# use. A device that reaches this image by OTA never emits it, and a try\n"
      "# that failed there was never repeated. The script leaves at once when it\n"
      "# has nothing to do.\n"
      "start on stopped finish\n"
      "start on first-use-finished\n"
      "\n"
      "console none\n"
      "\n"
      "script\n"
      "    FLAG=/var/luna/preferences/ce-ipk-handler-registered\n"
      "    LOG=/var/log/ce-register-ipk-handler.log\n"
      "    [ -f $FLAG ] && exit 0\n"
      "    # Before first use is over, leave at once: a run still going when\n"
      "    # first-use-finished arrives makes upstart drop that trigger.\n"
      "    if [ \"$UPSTART_EVENT\" != \"first-use-finished\" ] \\\n"
      "       && [ ! -f /var/luna/preferences/ran-first-use ]; then exit 0; fi\n"
      "    AM=palm://com.palm.applicationManager\n"
      "    # wait for LunaSysMgr to be answering before registering\n"
      "    n=0\n"
      "    while [ $n -lt 60 ]; do\n"
      "        pidof LunaSysMgr >/dev/null 2>&1 && break\n"
      "        sleep 2; n=$((n+1))\n"
      "    done\n"
      "    sleep 10\n"
      "    # exactly Preware's payload: no streamable key, so it defaults true\n"
      "    luna-send -n 1 $AM/addResourceHandler \\\n"
      "        '{\"extension\":\"ipk\",\"mimeType\":\"application/vnd.webos.ipk\",\"appId\":\"org.webosinternals.preware\"}' \\\n"
      "        </dev/null >/dev/null 2>&1\n"
      "    sleep 2\n"
      "    # verify before flagging: handler must be Preware AND streamable.\n"
      "    # Create the probe file first -- getResourceInfo was only ever tested\n"
      "    # against a file that exists, so do not depend on it tolerating one\n"
      "    # that does not.\n"
      "    mkdir -p /media/internal/downloads 2>/dev/null\n"
      "    touch /media/internal/downloads/.ce-probe.ipk 2>/dev/null\n"
      "    R=$(luna-send -n 1 $AM/getResourceInfo \\\n"
      "        '{\"uri\":\"file:///media/internal/downloads/.ce-probe.ipk\"}' </dev/null 2>&1)\n"
      "    case \"$R\" in\n"
      "        *org.webosinternals.preware*canStream*true*|*canStream*true*org.webosinternals.preware*)\n"
      "            touch $FLAG\n"
      "            echo \"$(date 2>/dev/null) registered: $R\" >> $LOG 2>/dev/null ;;\n"
      "        *)\n"
      "            echo \"$(date 2>/dev/null) NOT registered, will retry next boot: $R\" \\\n"
      "                 >> $LOG 2>/dev/null ;;\n"
      "    esac\n"
      "    rm -f /media/internal/downloads/.ce-probe.ipk 2>/dev/null\n"
      "end script\n", 0o644)
    log("  ce-register-ipk-handler job installed (runtime addResourceHandler)")

    # (b-1) CE's cryptofs services onto the bus. A preload's first-boot install
    # (app-install, plain ipkg: a fresh flash and every Full Erase) unpacks a
    # service but writes no hub registration; only LunaSysMgr's installer does
    # (an OTA goes through it, in ce-ota-finish). Without it the Photos editor
    # cannot save: "Service does not exist", ls-hubd "Service not listed in
    # service files" (seen on 600117 after a Full Erase). So write what that
    # installer writes, a role and a .service file on both hubs, and have the
    # hub rescan. Every boot: a Full Erase wipes /var/palm/ls2 and the preload
    # pass installs again. Proven by hand on the test TouchPad; no reboot needed.
    # It also creates /var/palm/tokens, which the service's jail needs and which
    # does not exist after a Full Erase until some other app's jail makes it.
    if not CE_CRYPTOFS_SERVICES:
        sys.exit("ERROR: no CE cryptofs services recorded; the Photos edit did not run")
    for n in CE_CRYPTOFS_SERVICES:
        if n.startswith("com.palm.") or not n.endswith(".service"):
            # com.palm.* would run on the private hub and hang (outbound []), and
            # a launcher file not ending in .service is ignored by D-Bus.
            sys.exit(f"ERROR: cryptofs service {n}: must be outside com.palm and end in .service")
    w("etc/event.d/ce-register-cryptofs-services",
      "# ce-register-cryptofs-services — webOS CE: put the services CE ships in\n"
      "# its staged preloads on the bus. The preload pass installs them with plain\n"
      "# ipkg, which writes no hub registration. See bake.py (b-1).\n"
      "\n"
      "start on stopped finish\n"
      "start on first-use-finished\n"
      "\n"
      "console none\n"
      "\n"
      "script\n"
      "    LOG=/var/log/ce-register-cryptofs-services.log\n"
      "    log() { echo \"$(date 2>/dev/null) $*\" >> $LOG 2>/dev/null; }\n"
      "    L2=/var/palm/ls2\n"
      "    # The service runs in the triton-inst jail, which mounts /var/palm/tokens\n"
      "    # but, unlike the default and game jails, never creates it. After a Full\n"
      "    # Erase nothing has, so the jailer fails and the service never starts\n"
      "    # (seen on 600118). Create it the way jail_default.conf does.\n"
      "    mkdir -p /var/palm/tokens; chmod 770 /var/palm/tokens; chown 0.5000 /var/palm/tokens\n"
      "    changed=\"\"\n"
      f"    for N in {' '.join(CE_CRYPTOFS_SERVICES)}; do\n"
      "        [ -f $L2/services/pub/$N ] && [ -f $L2/services/prv/$N ] && continue\n"
      "        D=/media/cryptofs/apps/usr/palm/services/$N\n"
      "        # the preload pass may not have installed it yet: wait up to 15 minutes\n"
      "        n=0\n"
      "        while [ ! -f $D/services.json ] && [ $n -lt 90 ]; do sleep 10; n=$((n+1)); done\n"
      "        if [ ! -f $D/services.json ]; then log \"$N: not installed -- next boot\"; continue; fi\n"
      "        mkdir -p $L2/roles/pub $L2/roles/prv $L2/services/pub $L2/services/prv\n"
      "        for B in pub prv; do\n"
      "            printf '{\\n\\t\"role\": {\\n\\t\\t\"exeName\": \"js\",\\n\\t\\t\"type\": \"regular\",\\n\\t\\t\"allowedNames\": [\"%s\"]\\n\\t},\\n\\t\"permissions\": [\\n\\t\\t{\\n\\t\\t\\t\"service\": \"%s\",\\n\\t\\t\\t\"outbound\": [\"*\"],\\n\\t\\t\\t\"inbound\": [\"*\"]\\n\\t\\t}\\n\\t]\\n}\\n' $N $N > $L2/roles/$B/$N.json\n"
      "            printf '[D-BUS Service]\\nName=%s\\nExec=/usr/bin/run-js-service -n %s\\n' $N $D > $L2/services/$B/$N\n"
      "        done\n"
      "        changed=\"$changed $N\"\n"
      "    done\n"
      "    [ -n \"$changed\" ] || exit 0\n"
      "    ls-control scan-services >/dev/null 2>&1\n"
      "    sleep 3\n"
      "    # verify on the bus, not the files: an unknown method means the hub found it\n"
      "    for N in $changed; do\n"
      "        for P in \"\" \"-P\"; do\n"
      "            R=$(luna-send $P -n 1 palm://$N/ceprobe '{}' </dev/null 2>&1)\n"
      "            case \"$R\" in\n"
      "                *\"Unknown method\"*) log \"$N: registered ($P)\" ;;\n"
      "                *) log \"$N: NOT on the bus ($P): $R\" ;;\n"
      "            esac\n"
      "        done\n"
      "    done\n"
      "end script\n", 0o644)
    log(f"  ce-register-cryptofs-services job installed: {' '.join(CE_CRYPTOFS_SERVICES)}")

    # (b-2) Video mimetypes -> the CE Videos app, the same way. The stock
    # system-default entries point at com.palm.app.videoplayer (streamable);
    # handing off through that id left an extra card behind the Browser (seen
    # on hardware 2026-09-14), so the app is registered directly as the
    # active handler: Browser + one Videos card. addResourceHandler only
    # ADDS an alternate here (a system-default already exists), so each type is
    # then made active with swapResourceHandler (param is mimeType, not mime).
    # Two lookups exist: by the server's Content-Type (Browser: video/mp4) and
    # by extension, which resolves through Palm pseudo-mimes such as
    # video/mp4-generic (file:// opens, attachments). Both are registered: the
    # canonical mime and whatever mimeTypeForExtension reports at runtime.
    # Verify-then-flag on a probe .mp4 file URI, like the ipk job.
    VIDEO_TYPES = (("mp4", "video/mp4"), ("m4v", "video/x-m4v"), ("3gp", "video/3gpp"),
                   ("3g2", "video/3gpp2"), ("mov", "video/quicktime"),
                   ("webm", "video/webm"), ("mkv", "video/x-matroska"))
    vreg = "".join(
        f"    register {ext} {mime}\n"
        f"    register {ext} \"$(mime_for_ext {ext})\"\n" for ext, mime in VIDEO_TYPES)
    w("etc/event.d/ce-register-video-handler",
      "# ce-register-video-handler — webOS CE: make the Videos app\n"
      "# (com.palm.app.videos) the active, streamable handler for video\n"
      "# files and URLs, at RUNTIME (see ce-register-ipk-handler for why not a\n"
      "# static command-resource-handlers.json entry). The stock system-default\n"
      "# entries stay as alternates; com.palm.app.videoplayer hosts the same player.\n"
      "\n"
      "# Boot trigger too: first-use-finished is emitted once, at the end of first\n"
      "# use. A device that reaches this image by OTA never emits it, and a try\n"
      "# that failed there was never repeated. The script leaves at once when it\n"
      "# has nothing to do.\n"
      "start on stopped finish\n"
      "start on first-use-finished\n"
      "\n"
      "console none\n"
      "\n"
      "script\n"
      "    FLAG=/var/luna/preferences/ce-video-handler-registered\n"
      "    LOG=/var/log/ce-register-video-handler.log\n"
      "    [ -f $FLAG ] && exit 0\n"
      "    # Before first use is over, leave at once: a run still going when\n"
      "    # first-use-finished arrives makes upstart drop that trigger.\n"
      "    if [ \"$UPSTART_EVENT\" != \"first-use-finished\" ] \\\n"
      "       && [ ! -f /var/luna/preferences/ran-first-use ]; then exit 0; fi\n"
      "    AM=palm://com.palm.applicationManager\n"
      "    APP=com.palm.app.videos\n"
      "    n=0\n"
      "    while [ $n -lt 60 ]; do\n"
      "        pidof LunaSysMgr >/dev/null 2>&1 && break\n"
      "        sleep 2; n=$((n+1))\n"
      "    done\n"
      "    sleep 12\n"
      "    mime_for_ext() {\n"
      "        luna-send -n 1 $AM/mimeTypeForExtension \"{\\\"extension\\\":\\\"$1\\\"}\" </dev/null 2>/dev/null \\\n"
      "            | sed -n 's/.*\"mimeType\": *\"\\([^\"]*\\)\".*/\\1/p' | sed 's#\\\\/#/#g'\n"
      "    }\n"
      "    register() {\n"
      "        [ -n \"$2\" ] || return 0\n"
      "        luna-send -n 1 $AM/addResourceHandler \\\n"
      "            \"{\\\"extension\\\":\\\"$1\\\",\\\"mimeType\\\":\\\"$2\\\",\\\"appId\\\":\\\"$APP\\\"}\" \\\n"
      "            </dev/null >/dev/null 2>&1\n"
      "        R=$(luna-send -n 1 $AM/listAllHandlersForMime \"{\\\"mime\\\":\\\"$2\\\"}\" </dev/null 2>&1)\n"
      "        # only the activeHandler block counts -- the alternates follow it\n"
      "        A=$(echo \"$R\" | sed -n 's/.*\"activeHandler\": *{\\([^}]*\\)}.*/\\1/p')\n"
      "        case \"$A\" in *$APP*) return 0 ;; esac\n"
      "        IDX=$(echo \"$R\" | tr '}' '\\n' | grep \"$APP\" | grep -o '\"index\": *[0-9]*' | grep -o '[0-9]*' | head -1)\n"
      "        [ -n \"$IDX\" ] && luna-send -n 1 $AM/swapResourceHandler \\\n"
      "            \"{\\\"mimeType\\\":\\\"$2\\\",\\\"index\\\":$IDX}\" </dev/null >/dev/null 2>&1\n"
      "    }\n"
      + vreg +
      "    sleep 2\n"
      "    mkdir -p /media/internal/downloads 2>/dev/null\n"
      "    touch /media/internal/downloads/.ce-probe.mp4 2>/dev/null\n"
      "    R=$(luna-send -n 1 $AM/getResourceInfo \\\n"
      "        '{\"uri\":\"file:///media/internal/downloads/.ce-probe.mp4\"}' </dev/null 2>&1)\n"
      "    case \"$R\" in\n"
      "        *$APP*canStream*true*|*canStream*true*$APP*)\n"
      "            touch $FLAG\n"
      "            echo \"$(date 2>/dev/null) registered: $R\" >> $LOG 2>/dev/null ;;\n"
      "        *)\n"
      "            echo \"$(date 2>/dev/null) NOT registered, will retry next boot: $R\" \\\n"
      "                 >> $LOG 2>/dev/null ;;\n"
      "    esac\n"
      "    rm -f /media/internal/downloads/.ce-probe.mp4 2>/dev/null\n"
      "end script\n", 0o644)
    log("  ce-register-video-handler job installed (runtime add+swapResourceHandler)")

    # (c) LunaCE tweak definitions: Tweaks-framework preference files that
    # surface LunaCE's extra features (mini cards, gestures, wave launcher,
    # ...) in the Tweaks app. They belong in the tweaks.prefs service's
    # preferences dir on CRYPTOFS — ship via the ce-cryptofs-seed apps/ tree.
    # Inert until the user installs Tweaks via Preware; defaults are all off.
    TWEAKS = os.path.join(ATI, "LunaCE-Tweaks")
    if not os.path.isdir(TWEAKS):
        sys.exit(f"ERROR: missing {TWEAKS}")
    tn = 0
    for fn in sorted(os.listdir(TWEAKS)):
        if fn.endswith(".json"):
            wcopy(f"{SEED}/apps/usr/palm/services/org.webosinternals.tweaks.prefs/"
                  f"preferences/{fn}", os.path.join(TWEAKS, fn), 0o644)
            tn += 1
    log(f"  {tn} LunaCE tweak definitions staged for the cryptofs seed")

    # (d) Developer mode stays ON: LunaSysService reads [Debug]
    # turnOnNovacomAtStart from /etc/palm/sysservice.conf (EMPTY in stock) and
    # forces novacom on at every boot via setnovacommode — so whatever removed
    # /var/gadget/novacom_enabled post-flash gets undone at the next boot.
    # (The file itself is also still baked by the community-firstuse overlay.)
    # Caveat: a manual dev-mode-off therefore only lasts until reboot.
    w("etc/palm/sysservice.conf", "[Debug]\nturnOnNovacomAtStart=true\n", 0o644)
    log("  sysservice.conf: turnOnNovacomAtStart=true")

    # (e) Default keyboard size -> small. LunaCE's VirtualKeyboardPreferences
    # reads systemservice pref x_palm_virtualkeyboard_settings (a STRING of
    # JSON, exactly what its saveSettings writes); "keyboard size" -1 = small
    # (0 default, 1 large, -2 XS). Seeding only the size key is deliberate:
    # layout/language stay unset so the locale-driven first-use flow still
    # picks them, and the first saveSettings persists them WITH this size.
    # ... and the status-bar carrier string: LunaCE falls back to a hardcoded
    # "HP webOS" unless sysUiUseCustomCarrierString/sysUiCarrierString (the
    # same systemservice prefs the Tweaks toggles write) say otherwise — HP
    # is long gone, default to "webOS CE" out of the box.
    dp = sdata("./etc/palm/defaultPreferences.txt").decode()
    dp = sure_replace(dp, '"preferences": {',
                      '"preferences": {\n'
                      '\t\t"x_palm_virtualkeyboard_settings": '
                      '"{\\"keyboard size\\": -1}",\n'
                      '\t\t"sysUiUseCustomCarrierString": true,\n'
                      '\t\t"sysUiCarrierString": "webOS CE",',
                      "defaultPreferences preferences anchor", count=1)
    w("etc/palm/defaultPreferences.txt", dp, 0o644)
    log("  default keyboard size -> small (-1); carrier string -> webOS CE")

    # (f) com.palm.accountservices launches WITHOUT the node fork server.
    #
    # The account service (dir com.palm.service.palmprofile, bus name
    # com.palm.accountservices — the backend for the whole webOS Account /
    # OOBE flow, see build/community-firstuse) is hub-launched on demand via
    # /usr/bin/run-js-service. That script picks the node FORK SERVER whenever
    # /var/palm/node/fork exists (always, on this ROM) for any service the
    # jailer leaves alone — which is every com.palm.* ROM service.
    #
    # Diagnosed live 2026-08-18 on 600014: that fork can WEDGE. node_spawner
    # sits alive poll-waiting, the fork server never logs "Changing to
    # directory", and ls-hubd — believing a launch is still in flight — queues
    # EVERY call to the service forever, answering nothing. The account app
    # then black-screens / hangs / replays setup (its probe times out), and a
    # card launched during the wedge stays broken until it is closed. Symptom
    # to grep for: keymanager logging "com.palm.accountservices is not
    # running" every 5 minutes for a whole boot. Recovery without a reflash is
    # `kill <the stuck node_spawner>`.
    #
    # Fix: ship a copy of the launcher with fork mode hard-off and point ONLY
    # this service's dbus launcher at it. fork=off is a well-trodden path (it
    # is what every jailed third-party service already uses, and what the
    # community 3.0.5 ipk effectively ran under); startup costs one fresh node
    # process instead of a fork, and the service idle-quits either way.
    # Deliberately NOT applied to run-js-service itself: every other JS
    # service keeps the stock launcher, so the blast radius is one service.
    # Verified live on 600014 before shipping: launched by hand through this
    # script the service came up as a plain process with ZERO fork-server log
    # lines and answered getAccountToken in ~1s.
    log("tier: accountservices nofork launcher")
    rjs = sdata("./usr/bin/run-js-service")
    rjs_nofork = rjs.replace(
        b"# Set fork default based on result of upstart check\n"
        b"if [ -f /var/palm/node/fork ]; then\n"
        b"\tfork=on\n"
        b"fi\n",
        b"# webOS CE: the fork server is deliberately DISABLED in this copy.\n"
        b"# Used by com.palm.accountservices and com.palm.app.backup.service\n"
        b"# (see bake.py); every other JS service still uses run-js-service.\n"
        b"fork=off\n")
    if rjs_nofork == rjs:
        sys.exit("ERROR: run-js-service fork-default block not found — "
                 "the launcher changed; re-check the nofork patch")
    if b"/var/palm/node/fork" in rjs_nofork:
        sys.exit("ERROR: run-js-service-nofork still references the fork flag file")
    w("usr/bin/run-js-service-nofork", rjs_nofork, 0o755)
    acsvc = sdata("./usr/share/dbus-1/system-services/"
                  "com.palm.accountservices.service").decode()
    acsvc = sure_replace(acsvc, "Exec=/usr/bin/run-js-service ",
                         "Exec=/usr/bin/run-js-service-nofork ",
                         "accountservices dbus launcher", count=1)
    w("usr/share/dbus-1/system-services/com.palm.accountservices.service",
      acsvc, 0o644)
    log("  com.palm.accountservices -> /usr/bin/run-js-service-nofork")

    # 19c-2) PmWanDaemon: stop it respawn-thrashing on a Wi-Fi TouchPad.
    #
    # The stock job checks the radio tokens and, with no modem, falls off the
    # end of its script WITHOUT exec'ing anything. So it exits 0 immediately,
    # `respawn` restarts it, and it exits again -- until upstart gives up with
    #     PmWanDaemon respawn_count: 12 > respawn_limit: 10
    #     PmWanDaemon respawning too fast, stopped
    # On this Doctor's target (topaz WIFI) there is no radio, so that happens
    # on every `stopped configurator`, i.e. every boot and every Luna Restart.
    #
    # Why CE cares: that limit-stop happens INSIDE upstart's event handling,
    # and the jobs spawned next in the same tick die with SIGSEGV in
    # job_run_process -- captured on 600049 and 600050, both times with this
    # exact preamble, and absent from three controls that started the same jobs
    # on the same event without PmWanDaemon at its limit. The children are
    # ce-firstboot-tweaks and ce-remove-preloads, which is why the crash looked
    # like ours. It is not: it is a use-after-free in this ancient upstart, and
    # the respawn thrash is what lights the fuse.
    #
    # This removes the TRIGGER, not the bug -- any job tripping a respawn limit
    # during event handling could do the same, though nothing else here does.
    #
    # A pre-start gate rather than deleting the job or dropping `respawn`:
    # a 4G TouchPad flashed with this image must keep working. No radio -> the
    # job never reaches `running`, so there is nothing to respawn; radio
    # present -> untouched stock behaviour, respawn included. See
    # Docs/4G-TOUCHPAD.md.
    log("tier: PmWanDaemon pre-start radio gate (stops the respawn thrash)")
    wan = sdata("./etc/event.d/PmWanDaemon").decode("utf-8")
    wan = sure_replace(
        wan,
        "start on stopped configurator\n",
        "start on stopped configurator\n"
        "\n"
        "# webOS CE: refuse to start at all without a radio. Runs as `sh -e`, so\n"
        "# every test is written to exit explicitly rather than fall through.\n"
        "pre-start script\n"
        "    if [ -f /dev/tokens/RadioType ]; then\n"
        "        [ \"`cat /dev/tokens/RadioType`\" != \"0\" ] || exit 1\n"
        "        exit 0\n"
        "    fi\n"
        "    if [ -f /dev/tokens/MODEM ]; then\n"
        "        [ \"`cat /dev/tokens/MODEM`\" != \"N\" ] || exit 1\n"
        "        exit 0\n"
        "    fi\n"
        "    exit 1\n"
        "end script\n",
        "PmWanDaemon pre-start radio gate", count=1)
    w("etc/event.d/PmWanDaemon", wan, 0o644)

    # 19d) RETIRED: the reboot tripwire (log-only shims over /sbin/reboot and
    # /sbin/telinit, 600011..600058). It was never behaviour-neutral. /sbin/halt
    # and /sbin/poweroff are SYMLINKS to /sbin/reboot, and /sbin/reboot is
    # upstart's reboot(8), which picks halt vs power-off vs reboot from
    # basename(argv[0]) alone. A `#!/bin/sh` shim cannot preserve argv[0], so
    # `exec /sbin/reboot.real "$@"` presented the name "reboot.real" — an
    # unknown name, which that binary treats as the reboot default. powerd
    # calls /sbin/poweroff for machineOff, so from 600011 on EVERY power-off
    # request (the power menu's Shut Down, and critical-battery shutdown) came
    # back as a reboot. Reported against RC2 as "Shut Down only reboots".
    # Anything that replaces these three names again must keep argv[0] intact
    # (same-named binaries in their own directory, not one shim for all three).
    # 19e) skip-setup profile name. Skipping account setup does NOT create the
    # profile in the OOBE app — it only closes. On the next boot
    # /etc/event.d/firstuse-createDefaultAccount calls the stock palmprofile
    # service, whose CreateProfileCommandAssistant hardcodes the placeholder
    # "Dr. Skipped Firstuse"; on a palmprofile row `username` IS the display
    # name, so that is what the user sees in Settings. Rewrite the literal in
    # BOTH files that carry it: the creator, and the community util's sentinel
    # comparison (which must keep matching or a later real sign-in stops being
    # able to rename the placeholder row).
    log('tier: skip-setup profile name ("Dr. Skipped Firstuse" -> "webOS User")')
    OLD_PN, NEW_PN = b"Dr. Skipped Firstuse", b"webOS User"
    cpa_rel = ("usr/palm/services/com.palm.service.palmprofile/handlers/"
               "CreateProfileCommandAssistant.js")
    cpa = read_rootfs(ROOTFS_TGZ, exact=["./" + cpa_rel])["./" + cpa_rel]
    if OLD_PN not in cpa["data"]:
        raise SystemExit(f"[bake] FATAL: {OLD_PN.decode()!r} not in stock {cpa_rel} "
                         "— the skip-setup profile name moved; re-check the handler")
    w(cpa_rel, cpa["data"].replace(OLD_PN, NEW_PN), cpa.get("mode", 0o644))
    # the util is already in the overlay (community-firstuse layer) — patch in place
    ppu_rel = ("usr/palm/services/com.palm.service.palmprofile/utils/"
               "palm_profile_util.js")
    ppu_path = os.path.join(OUT_ROOT, ppu_rel)
    if not os.path.exists(ppu_path):
        raise SystemExit(f"[bake] FATAL: {ppu_rel} missing from the overlay — "
                         "the community-firstuse layer should have baked it")
    with open(ppu_path, "rb") as f:
        ppu = f.read()
    if OLD_PN not in ppu:
        raise SystemExit(f"[bake] FATAL: {OLD_PN.decode()!r} not in {ppu_rel} — "
                         "the rename sentinel moved; re-check palm_profile_util.js")
    n_pn = ppu.count(OLD_PN)
    w(ppu_rel, ppu.replace(OLD_PN, NEW_PN), os.stat(ppu_path).st_mode & 0o777)
    log(f"  profile placeholder renamed in 2 files ({n_pn} sentinel occurrence(s))")

    # 19z) HP's name out of the wording people see. "HP TouchPad" becomes
    # "webOS TouchPad"; elsewhere "HP" is dropped ("HP webOS Account" ->
    # "webOS Account"). hp_wording.py holds the strings, the rules, and the
    # reason a phrase has to change in the source and in the tables' keys at
    # once; its docstring also lists what is deliberately not touched.
    #
    # This is the last tier that writes app files, on purpose: it edits
    # whatever the image holds once every app tier has laid its files down
    # (the community Accounts, Messaging and system UI, and the apps baked
    # from apps/), and a tier after it would put an unedited file back.
    log('tier: HP wording ("HP TouchPad" -> "webOS TouchPad", "HP" dropped elsewhere)')
    HPW_APPS = (
        ("usr/palm/applications/com.palm.app.accounts", hp_wording.ACCOUNTS_APP, "Accounts"),
        ("usr/lib/luna/system/luna-systemui", hp_wording.SYSTEMUI, "system UI"),
        ("usr/palm/applications/com.palm.app.swmanager", hp_wording.SWMANAGER, "Software Manager"),
    )
    AUI = "usr/palm/frameworks/accounts.ui/submission/"
    HPW_NAMES = ("etc/prefs/properties/deviceName", "etc/prefs/properties/deviceNameBranded")
    hpw_stock = read_rootfs(
        ROOTFS_TGZ, exact=[f"./{r}" for r in HPW_NAMES],
        prefixes=[f"./{r}/" for r, _, _ in HPW_APPS] + [f"./{AUI}"])

    def hpw_cur(rel):
        """What the image holds at this point: an earlier tier's file, else stock's."""
        p = os.path.join(OUT_ROOT, rel)
        if os.path.isfile(p):
            with open(p, "rb") as f:
                return f.read()
        e = hpw_stock.get(f"./{rel}")
        if e and e["type"] == "file" and f"/{rel}" not in removes:
            return e["data"]
        return None

    # (a) Enyo apps in the rootfs: the phrase in the source, and in every
    # string table its key and value
    for rel, keys, what in HPW_APPS:
        names = {n[len(f"./{rel}/"):] for n in hpw_stock if n.startswith(f"./{rel}/")}
        for dp, _dn, fns in os.walk(os.path.join(OUT_ROOT, rel)):
            for fn in fns:
                names.add(os.path.relpath(os.path.join(dp, fn), os.path.join(OUT_ROOT, rel)))
        tables, sources = {}, {}
        for n in sorted(names):
            is_table = n.startswith("resources/") and n.count("/") == 1 and n.endswith(".json")
            if not is_table and (n.startswith("resources/") or not n.endswith(".js")):
                continue
            data = hpw_cur(f"{rel}/{n}")
            if data is None:
                continue
            if is_table:
                tables[n[len("resources/"):]] = data.decode("utf-8")
            else:
                sources[n] = data.decode("utf-8")
        # plus whatever sends people to HP's dead support address
        keys = dict(keys, **hp_wording.find_phrases(sources, hp_wording.SUPPORT_URL))
        new_tables, new_sources = hp_wording.apply(tables, sources, keys, what)
        for n, text in sorted(new_tables.items()):
            w(f"{rel}/resources/{n}", text.encode("utf-8"), 0o644)
        for n, text in sorted(new_sources.items()):
            w(f"{rel}/{n}", text.encode("utf-8"), 0o644)

    # (b) the same for two apps that are staged ipks (installed to cryptofs on
    # first boot): Email's default signature and Music's empty-library text
    def hpw_staged(keys, what):
        def edit(approot):
            for rel in hp_wording.edit_app(approot, keys, what):
                log(f"  edited  {what}: {rel}")
        return edit

    def edit_email(approot):
        # CE's Email is apps/com.palm.app.email: the stock 3.0.13600 tree with the
        # email plan's phase 4 changes ("Change login settings" opens an OAuth
        # account's own sign-in page; a default signature is never saved as a typed
        # one). It must still be the stock app's files and no others, so a changed
        # stock ipk fails here instead of shipping a mix. The wording pass then runs
        # over it as it did over the stock tree. The declared version is left alone.
        src = os.path.join(PROJ, "apps", "com.palm.app.email")
        def tree(root):
            return {os.path.relpath(os.path.join(dp, fn), root) for dp, _, fns in os.walk(root) for fn in fns}
        ours, theirs = tree(src), tree(approot)
        if ours != theirs:
            sys.exit(f"ERROR: apps/com.palm.app.email does not match the stock Email ipk's files: "
                     f"only in apps/ {sorted(ours - theirs)[:8]}, only in the ipk {sorted(theirs - ours)[:8]}")
        changed = 0
        for rel in sorted(ours):
            with open(os.path.join(src, rel), "rb") as f:
                mine = f.read()
            with open(os.path.join(approot, rel), "rb") as f:
                stock = f.read()
            if mine != stock:
                with open(os.path.join(approot, rel), "wb") as f:
                    f.write(mine)
                log(f"  edited  Email: {rel}")
                changed += 1
        if not 1 <= changed <= 12:
            sys.exit(f"ERROR: apps/com.palm.app.email changes {changed} files of the stock Email (expected a handful)")
        with open(os.path.join(approot, "mail/source/settings/MasterSettings.js"), encoding="utf-8") as f:
            if "signInUI" not in f.read():
                sys.exit("ERROR: Email's MasterSettings.js lacks the sign-in page change")
        hpw_staged(hp_wording.EMAIL, "Email")(approot)

    repack_staged_ipk("./usr/palm/ipkgs/com.palm.app.email/com.palm.app.email_3.0.13600_all.ipk",
                      "com.palm.app.email", edit_email)
    # The addressing library's popup, guarded (system/; found by Lunacy in Email's compose).
    rel = "usr/palm/frameworks/enyo/0.10/framework/lib/addressing/AddressingPopup.js"
    wcopy(rel, os.path.join(SYSTEM, rel), 0o644)
    repack_staged_ipk("./usr/palm/ipkgs/com.palm.app.musicplayer/"
                      "com.palm.app.musicplayer_3.0.8000_all.ipk",
                      "com.palm.app.musicplayer", hpw_staged(hp_wording.MUSIC, "Music"))

    # (c) the accounts library is finished files in system/ (tier 11d ships
    # them); it must already carry this module's edit
    if not hp_wording.done(os.path.join(
            SYSTEM, "usr/palm/frameworks/enyo/0.10/framework/lib/accounts"), hp_wording.ACCOUNTS_LIB):
        sys.exit("ERROR: system/ accounts library still spells HP's phrases; "
                 "run build/full-ce/hp_wording.py")

    # (d) accounts.ui, the Mojo twin of that library: "#{capability} HP Synergy
    # Services". The same idea done wholesale: the two words go from the
    # source and from every table, key and value alike.
    aui_done = []
    for name in sorted(hpw_stock):
        rel = name[2:]
        if not rel.startswith(AUI) or not rel.endswith((".js", "strings.json")):
            continue
        data = hpw_cur(rel)
        if data is None or b"HP Synergy" not in data:
            continue
        w(rel, data.replace(b"HP Synergy", b"Synergy"), 0o644)
        aui_done.append(rel[len(AUI):])
    if sorted(aui_done) != ["41/concatenated.js", "41/javascript/template-list-assistant.js",
                            "41/resources/de/strings.json", "41/resources/es/strings.json",
                            "41/resources/fr/strings.json", "41/resources/it/strings.json",
                            "41accounts_ui.js"]:
        sys.exit(f"ERROR: HP wording: accounts.ui files with \"HP Synergy\" are not the "
                 f"expected seven: {sorted(aui_done)}")

    # (e) Messaging's first-launch text. The community build has no string
    # tables, so this is the source literal.
    rel = "usr/palm/applications/com.palm.app.messaging/app/firstlaunch/FirstLaunchConstants.js"
    data = hpw_cur(rel)
    if data is None:
        sys.exit(f"ERROR: HP wording: /{rel} was not laid down by the Messaging tier")
    w(rel, sure_replace(data.decode("utf-8"), "connected with your HP webOS phone",
                        "connected with your webOS phone",
                        "Messaging first launch: HP webOS phone", count=1).encode("utf-8"), 0o644)

    # (f) the device's default name, which Device Info, Bluetooth and the
    # account server's device list all start from
    for rel in HPW_NAMES:
        v = hpw_stock[f"./{rel}"]["data"]
        if not v.startswith(b"HP TouchPad"):
            sys.exit(f"ERROR: HP wording: /{rel} is {v!r}, expected it to start \"HP TouchPad\"")
        w(rel, b"webOS" + v[2:], 0o644)

    # (g) the vendor each app names: "HP" -> "webOS Archive", in the appinfo,
    # packageinfo and preload-manifest files of the rootfs. Apps inside staged
    # ipks get the same in repack_staged_ipk. Not the ipks CE stages as it
    # received them (Maps, the App Catalog) nor the dead payment service.
    VENDOR_ROOTS = ("usr/palm/applications/", "usr/palm/packages/", "usr/palm/ipkgs/",
                    "usr/lib/luna/system/")
    vendor_names = set()
    with tarfile.open(ROOTFS_TGZ, mode="r|gz") as tf:
        for m in tf:
            if (m.isfile() and m.name.startswith(tuple("./" + r for r in VENDOR_ROOTS))
                    and os.path.basename(m.name) in hp_wording.VENDOR_FILES):
                data = tf.extractfile(m).read()
                if hp_wording.vendor(data.decode("utf-8", "replace")) != data.decode("utf-8", "replace"):
                    hpw_stock[m.name] = {"type": "file", "data": data}
                    vendor_names.add(m.name[2:])
    for root in VENDOR_ROOTS:
        for dp, _dn, fns in os.walk(os.path.join(OUT_ROOT, root)):
            for fn in fns:
                if fn in hp_wording.VENDOR_FILES:
                    vendor_names.add(os.path.relpath(os.path.join(dp, fn), OUT_ROOT))
    vendor_done = 0
    for rel in sorted(vendor_names):
        data = hpw_cur(rel)
        if data is None:
            continue
        old = data.decode("utf-8", "replace")
        new = hp_wording.vendor(old)
        if new != old:
            w(rel, new.encode("utf-8"), 0o644)
            vendor_done += 1
    if vendor_done < 40:
        sys.exit(f"ERROR: HP wording: expected HP's vendor name in 40-odd rootfs files, "
                 f"changed {vendor_done}")
    log(f"  vendor is now {hp_wording.VENDOR} in {vendor_done} rootfs file(s)")

    # 20) merge changes.json (carry over community-firstuse removals, add ours)
    cf_cfg = {}
    cf_json = os.path.join(CF_OVERLAY, "changes.json")
    if os.path.exists(cf_json):
        cf_cfg = json.load(open(cf_json))
    all_removes = sorted(set(cf_cfg.get("remove", [])) | set(removes))
    changes = {
        "description": ("Full CE overlay, everything BAKED at final rootfs paths: "
                        "community first-use swap (AddToImage/OOBE webosaccount) "
                        "+ modern TLS (browser/luna/downloadmgr/mail ssl11 stacks "
                        "+ mojomail patches) + LunaCE + App Catalog + Maps 4.0.1 "
                        "+ the community core-apps suite (accounts/"
                        "messaging/phone/chatthreader/service.accounts/contacts."
                        "linker/contacts.plugin.messaging/enyo-accounts/enyo-"
                        "contactsui/messaging.library/luna-systemui) + Synergy "
                        "Revival generic (imlibpurple runtime baked, cryptofs "
                        "pieces seeded at first boot, device-setup fixes, "
                        "skype/legacy-IM/google-legacy stacks retired) + "
                        "help-redirect + full root-cert trust-store replay + "
                        "UberKernel + Preware/Govnah/USB-settings/BT-gamepad "
                        "pre-installed (Preware+Govnah ipkg status seeded) "
                        "+ woce-backup replacing the dead stock Backup app "
                        "(on-device backup/restore; its privileged helper and "
                        "the ls2/db8 grants that normally need a reboot are "
                        "baked, so it works on the first boot) "
                        f"+ Media-Internal via copy_binaries + 'webOS CE {CE_VERSION}' "
                        "version string (with 'HP webOS '->'webOS CE ' parser "
                        "patch in LunaSysMgr/libWebKitLuna/media binaries), "
                        "minus HP preloads. Generated by "
                        "full-ce/bake.py from AddToImage/ - do not edit by hand."),
        "ce_package": CE_PACKAGE,
        "remove": all_removes,
    }
    with open(os.path.join(OUT, "changes.json"), "w") as f:
        json.dump(changes, f, indent=2)
        f.write("\n")

    shutil.rmtree(tmp)
    externalise_job_scripts()
    verify_generated_sources()
    pack_cryptofs_seed(build_epoch)

    # Build manifest: BUILDMARK -> the exact inputs this overlay was baked
    # from. git describe covers the tracked tree (--dirty flags uncommitted
    # edits); the OEM jar and the LunaCE binary live OUTSIDE the repo, and
    # hashing every consumed ipk makes two builds comparable without a git
    # checkout. Written only after verify_generated_sources() — a manifest
    # must never describe a build that failed. build-ce-doctor.sh appends the
    # output JAR's hash after the repack. Tracked in git (manifests/).
    def sha256_file(path):
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for blk in iter(lambda: f.read(1 << 20), b""):
                h.update(blk)
        return h.hexdigest()

    lunace_bin = os.path.join(LUNACE, "bin", "LunaSysMgr-LunaCE-topaz")
    manifest = {
        "buildmark": mark,
        "variant": VARIANT,
        "buildtime": buildtime,
        "git": gitrev,                       # taken before this run wrote anything
        # sha256 over every file under AddToImage/ + the LunaCE binary;
        # build-ce-doctor.sh recomputes this and refuses a stale overlay
        "inputs_sha256": stamp,
        "build_epoch": build_epoch,          # SOURCE_DATE_EPOCH=<this> reproduces it
        "host_tools": {"openssl": ossl_ver,
                       "shell_check": "busybox ash" if shutil.which("busybox") else "host sh"},
        "oem_jar": {"path": os.path.relpath(jar, PROJ),
                    "sha256": sha256_file(jar)},
        "lunace_binary": {"path": lunace_bin, "sha256": sha256_file(lunace_bin)},
        "ipks": {os.path.relpath(p, PROJ): sha256_file(p) for p in sorted(
            set(IPK.values()) | set(OVERWRITE_IPKS.values())
            | set(FIRSTUSE_IPKS.values()) | set(variants.values()))},
    }
    mdir = os.path.join(HERE, "manifests")
    os.makedirs(mdir, exist_ok=True)
    mpath = os.path.join(mdir, f"{mark}.json")
    with open(mpath, "w") as f:
        json.dump(manifest, f, indent=2)
        f.write("\n")
    # the counter advances only for a bake that got this far
    with open(mark_file, "w") as f:
        f.write(f"{mark}\n")
    log(f"manifest: {os.path.relpath(mpath, PROJ)} (BUILDMARK -> {mark})")

    log(f"done: {OUT}")
    nf = sum(len(files) for _, _, files in os.walk(OUT_ROOT))
    sz = sum(os.path.getsize(os.path.join(dp, f))
             for dp, _dn, fns in os.walk(OUT_ROOT) for f in fns
             if not os.path.islink(os.path.join(dp, f)))
    log(f"overlay rootfs contains {nf} entries ({sz//1048576} MB); "
        f"removals: {len(all_removes)}")


if __name__ == "__main__":
    main()
