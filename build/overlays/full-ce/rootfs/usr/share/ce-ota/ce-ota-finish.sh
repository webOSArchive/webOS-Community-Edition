#!/bin/sh
# ce-ota-finish -- webOS CE: what an OTA cannot do from the update ramdisk.
#
# An OTA payload is a diff of the root filesystem, applied with no Luna, no
# bus and no cryptofs. This job does the rest on the first boot of the new
# image, and on later boots until every step has verified:
#
#   seed    files this image seeds into /media/cryptofs (a flash copies them
#           once, after first use)
#   apps    the apps the image carries as staged ipks (Calendar, Email, ...).
#           A flash installs them on first boot; an installed device keeps its
#           old copy when the ipk changed under the same version
#   feeds   leftovers of the feed versions of what this image now bakes,
#           and feed packages' records of changes the image now ships itself
#   gst     the GStreamer registry, which caches the plugin the image replaced
#   media   the default wallpaper, staged for a copy that runs once per flash
#   logo    bootie's still logo in NVRAM, which only the Doctor writes
#   kernel  the audio test package's backup of the kernel an update replaced
#   cleanup the update ramdisk left in /boot and the payload left where it
#           was staged
#
# Nothing here knows a version. What changed is worked out on the device from
# this image and the lists in /usr/share/ce-ota/finish/from-*.list, which hold
# the md5 of every staged ipk and every seed file of the images a device can
# have come from (build/ota/make-payload.py finish-list).
#
# House rules (see the other ce-* jobs): verify, then flag; a step that could
# not verify leaves the flag unset and the job tries again next boot; never
# fail loudly; / is read-only and is opened under the shared lock.
#
# Run by /etc/event.d/ce-ota-finish. Docs/OTA-PLAN.md section 2.2.

PREFS=/var/luna/preferences
FLAG=$PREFS/ce-ota-finish            # holds the BUILDMARK the steps finished for
LOGO_FLAG=$PREFS/ce-ota-finish-logo  # the same, for the NVRAM logo alone
APPLIED=$PREFS/ce-ota-finish-apps    # md5 of each staged ipk already reinstalled
LOG=/var/log/ce-ota-finish.log
LISTS=/usr/share/ce-ota/finish
APPS=/media/cryptofs/apps
T=/tmp/ce-ota-finish.$$

log() { echo "$(date 2>/dev/null) $*" >> "$LOG" 2>/dev/null; }
md5of() { md5sum "$1" 2>/dev/null | cut -c1-32; }

MARK=$(sed -n 's/^BUILDMARK=//p' /etc/palm-build-info 2>/dev/null)
[ -n "$MARK" ] || exit 0
[ "$(cat $FLAG 2>/dev/null)" = "$MARK" ] && [ "$(cat $LOGO_FLAG 2>/dev/null)" = "$MARK" ] && exit 0

# A device that has not finished first use on this image was flashed, not
# updated: the flash laid everything down and first use is about to wipe
# cryptofs anyway. Nothing to finish, now or later.
if [ ! -f $PREFS/ran-first-use ]; then
    mkdir -p $PREFS
    echo "$MARK" > $FLAG
    echo "$MARK" > $LOGO_FLAG
    log "$MARK: first use not finished, so this is a flash -- nothing to do"
    exit 0
fi

mkdir -p "$T" || exit 0
trap 'rm -rf "$T"' EXIT

# / is read-only; ce-firstboot-tweaks and ce-remove-preloads open it too.
# mkdir is atomic: a spinlock.
rootfs_rw() {
    _n=0
    while ! mkdir /tmp/.ce-rootfs-rw.lock 2>/dev/null && [ $_n -lt 60 ]; do sleep 1; _n=$((_n+1)); done
    mount -o remount,rw / 2>/dev/null
}
rootfs_ro() {
    sync
    mount -o remount,ro / 2>/dev/null
    rmdir /tmp/.ce-rootfs-rw.lock 2>/dev/null
}

# luna-send can wait for ever on a bus that is not answering.
lsq() {
    luna-send -n 1 "$@" < /dev/null > "$T/ls.out" 2>&1 &
    _p=$!
    _i=0
    while [ $_i -lt 20 ] && kill -0 $_p 2>/dev/null; do sleep 1; _i=$((_i+1)); done
    kill $_p 2>/dev/null
    cat "$T/ls.out" 2>/dev/null
}

# ---------------------------------------------------------------- logo ----
# Its own flag: a low battery must not hold the other steps back, nor make
# them run twice.
logo_in_nvram() {     # is this BootLogo.tga stored, whole, in the NVRAM partition?
    # trenchcoat lays each image at a 4 KB boundary (24576 after this path,
    # 32768 after a Doctor flash), so only those are tried. Searching every
    # byte in node took three and a half minutes on a TouchPad.
    _sz=$(wc -c < "$1" 2>/dev/null)
    [ -n "$_sz" ] && [ "$_sz" -gt 1024 ] || return 2
    _blocks=$(( (_sz + 4095) / 4096 ))
    _o=0
    while [ $_o -lt 256 ]; do
        dd if=/dev/mmcblk0p12 bs=4096 skip=$_o count=$_blocks 2>/dev/null \
            | dd bs=1 count=$_sz 2>/dev/null | cmp -s - "$1" && return 0
        _o=$((_o+1))
    done
    return 1
}

battery_percent() {
    # The TouchPad's gauge is the A6 at /sys/devices/i2c-3/3-0031/getpercent.
    # A second A6 node beside it reads 0, so take the highest reading.
    _best=""
    for _f in /sys/devices/i2c-*/*/getpercent /sys/class/power_supply/*/capacity; do
        [ -r "$_f" ] || continue
        _v=$(cat "$_f" 2>/dev/null | tr -cd '0-9')
        [ -n "$_v" ] || continue
        if [ -z "$_best" ] || [ "$_v" -gt "$_best" ]; then _best=$_v; fi
    done
    echo "$_best"
}

step_logo() {
    [ "$(cat $LOGO_FLAG 2>/dev/null)" = "$MARK" ] && return 0
    [ -f /boot/boot-images.tar.gz ] && [ -f /boot/image-update.xml ] && [ -x /sbin/trenchcoat ] \
        || { log "logo: no boot images or no trenchcoat in this image -- skipped"; return 1; }
    mkdir -p "$T/boot-images" && tar xzf /boot/boot-images.tar.gz -C "$T/boot-images" 2>/dev/null
    _tga=$(find "$T/boot-images" -name BootLogo.tga | head -1)
    [ -n "$_tga" ] || { log "logo: no BootLogo.tga in boot-images.tar.gz"; return 1; }
    if logo_in_nvram "$_tga"; then
        echo "$MARK" > $LOGO_FLAG
        rm -f /var/ce-ota-nvram-backup.img
        log "logo: NVRAM already holds this image's boot logo"
        return 0
    fi
    _pct=$(battery_percent)
    if [ -z "$_pct" ] || [ "$_pct" -lt 30 ]; then
        log "logo: battery at '${_pct:-unknown}' -- NVRAM not written, will try next boot"
        return 1
    fi
    # trenchcoat rewrites the whole partition, device tokens included.
    _bak=/var/ce-ota-nvram-backup.img
    dd if=/dev/mmcblk0p12 of=$_bak bs=1M 2>/dev/null && sync
    cmp -s /dev/mmcblk0p12 $_bak || { log "logo: could not save NVRAM -- not written"; rm -f $_bak; return 1; }
    # Sorted: trenchcoat writes the tokens back in the opposite order.
    /sbin/tokens --list 2>&1 | sort > "$T/tokens.before"
    ( cd "$(dirname "$_tga")" && /sbin/trenchcoat --config=/boot/image-update.xml ) >> "$LOG" 2>&1
    _rc=$?
    sync
    /sbin/tokens --list 2>&1 | sort > "$T/tokens.after"
    if [ $_rc -eq 0 ] && [ -s "$T/tokens.before" ] && cmp -s "$T/tokens.before" "$T/tokens.after" \
       && logo_in_nvram "$_tga"; then
        echo "$MARK" > $LOGO_FLAG
        rm -f $_bak
        log "logo: boot logo written to NVRAM, tokens unchanged (battery ${_pct}%)"
        return 0
    fi
    log "logo: NOT VERIFIED (trenchcoat exit $_rc). NVRAM as it was is kept in $_bak;"
    log "logo: restore with: dd if=$_bak of=/dev/mmcblk0p12 bs=1M"
    return 1
}

# ------------------------------------------------------------ cryptofs ----
cryptofs_writable() {
    _i=0
    while [ $_i -lt 60 ]; do
        grep -q " /media/cryptofs " /proc/mounts \
            && mkdir -p /media/cryptofs/.ce-ota-probe 2>/dev/null \
            && touch /media/cryptofs/.ce-ota-probe/w 2>/dev/null && break
        sleep 5
        _i=$((_i+1))
    done
    rm -rf /media/cryptofs/.ce-ota-probe 2>/dev/null
    [ $_i -lt 60 ]
}

# ---------------------------------------------------------------- seed ----
# For every file this image seeds: absent and new in this image -> copy;
# absent but seeded before -> the owner removed it, leave it; same -> nothing;
# equal to what an older image seeded -> replace; anything else -> the owner's
# own, leave it. Files an older image seeded and this one does not -> remove,
# if untouched.
#
# Since 3.3.0 the image carries the seed as one xz tar plus its list (md5, size,
# path), to keep / under 90% used; it is unpacked beside the store first and the
# rules above run on that copy. Images before it carried the tree itself.
SEED_XZ=/usr/palm/ce-seed/cryptofs.tar.xz
SEED_LIST=/usr/palm/ce-seed/cryptofs.list
SEED_STAGE=/media/cryptofs/.ce-ota-seed
step_seed() {
    rm -rf $SEED_STAGE
    if [ -f $SEED_XZ ] && [ -f $SEED_LIST ]; then
        _seed=$SEED_STAGE
        mkdir -p $_seed || return 1
        # /usr/bin/xz is a minimal decoder: stdin to stdout, no options
        if ! xz < $SEED_XZ | tar xf - -C $_seed 2>/dev/null; then
            log "seed: could not unpack $SEED_XZ"
            rm -rf $SEED_STAGE
            return 1
        fi
        awk '{ print $3 }' $SEED_LIST | grep -v ' ' > "$T/seed.new"
    else
        _seed=/usr/palm/ce-seed/cryptofs
        [ -d $_seed ] || return 0
        ( cd $_seed && find . -type f | sed 's#^\./##' | grep -v ' ' ) > "$T/seed.new"
    fi
    awk '$1 == "S" { print $2 "  " $3 }' $LISTS/from-*.list 2>/dev/null | sort -u > "$T/seed.old"
    _bad=0; _put=0; _kept=0; _sk=0
    while read _p; do
        _src=$_seed/$_p; _dst=/media/cryptofs/$_p
        _want=$(md5of "$_src")
        if [ ! -e "$_dst" ]; then
            grep -q "  $_p\$" "$T/seed.old" && continue
        else
            _have=$(md5of "$_dst")
            [ "$_have" = "$_want" ] && continue
            if ! grep -q "^$_have  $_p\$" "$T/seed.old"; then
                _kept=$((_kept+1)); log "seed: kept the device's own $_p"
                continue
            fi
        fi
        mkdir -p "$(dirname "$_dst")" 2>/dev/null
        cp -p "$_src" "$_dst.ce-new" 2>/dev/null && mv -f "$_dst.ce-new" "$_dst" 2>/dev/null
        if [ "$(md5of "$_dst")" = "$_want" ]; then _put=$((_put+1)); else
            _bad=$((_bad+1)); rm -f "$_dst.ce-new"; log "seed: FAILED to place $_p"; fi
        case $_p in smartkey/*) _sk=1 ;; esac
    done < "$T/seed.new"
    rm -rf $SEED_STAGE
    _gone=0
    while read _m _p; do
        grep -q "^$_p\$" "$T/seed.new" && continue
        [ "$(md5of "/media/cryptofs/$_p")" = "$_m" ] || continue
        rm -f "/media/cryptofs/$_p" && _gone=$((_gone+1))
    done < "$T/seed.old"
    log "seed: $_put placed, $_gone removed, $_kept kept as the device's own, $_bad failed"
    # SmartKeyService loads its dictionaries only at start (its job respawns it)
    if [ $_sk = 1 ] && killall SmartKeyService 2>/dev/null; then
        log "seed: restarted SmartKeyService to load its new dictionaries"
    fi
    [ $_bad -eq 0 ]
}

# ---------------------------------------------------------------- apps ----
installed_version() {
    awk -v p="$1" '$1 == "Package:" { on = ($2 == p) } on && $1 == "Version:" { print $2; exit }' \
        $APPS/usr/lib/ipkg/status 2>/dev/null
}

app_matches_ipk() {   # is every file of the ipk installed with the same bytes?
    rm -rf "$T/x"; mkdir -p "$T/x"
    ar p "$1" data.tar.gz 2>/dev/null | tar xzf - -C "$T/x" 2>/dev/null || return 1
    ( cd "$T/x" && find . -type f -print0 | xargs -0 md5sum 2>/dev/null | sort -k 2 ) > "$T/x.want"
    ( cd "$T/x" && find . -type f -print0 ) | ( cd $APPS && xargs -0 md5sum 2>/dev/null | sort -k 2 ) > "$T/x.have"
    [ -s "$T/x.want" ] && cmp -s "$T/x.want" "$T/x.have"
    _r=$?
    rm -rf "$T/x"
    return $_r
}

# Through LunaSysMgr's own installer, not the stock app-install script: that
# one runs plain ipkg, which lays the files down but writes no bus registration
# for a service the package brings (seen on a TouchPad: Photos' new service
# "does not exist" after app-install, also after a reboot and a rescan, and
# was on the bus at once after this call). The installer deletes the file it
# is given, so it gets a copy.
install_ipk() {
    _dir=/media/internal/.ce-ota-finish
    grep -q " /media/internal " /proc/mounts || _dir=/tmp/.ce-ota-finish
    # Its own file name each time. The installer deletes the file about a
    # second AFTER it reports SUCCESS; with one shared name it deleted the
    # next app's copy, and that install failed at once (seen on a TouchPad:
    # two of five).
    _f=$_dir/$(basename "$1")
    mkdir -p $_dir && cp "$1" "$_f" 2>/dev/null || { log "apps: no room for a copy of $1"; return 1; }
    # A reply file of its own, removed first: the loop below once read the
    # previous install's SUCCESS before this request had started, and killed it.
    _out="$T/inst.$(basename "$1").out"
    rm -f "$_out"
    luna-send -n 8 palm://com.palm.appinstaller/installNoVerify \
        "{\"target\":\"$_f\",\"subscribe\":true}" < /dev/null > "$_out" 2>&1 &
    _p=$!
    _i=0
    while [ $_i -lt 90 ]; do
        sleep 2
        grep -q '"status":"SUCCESS"\|FAILED' "$_out" 2>/dev/null && break
        kill -0 $_p 2>/dev/null || break
        _i=$((_i+1))
    done
    kill $_p 2>/dev/null
    # Let the installer finish with the file before anything else is asked of it.
    _i=0
    while [ $_i -lt 30 ] && [ -e "$_f" ]; do sleep 1; _i=$((_i+1)); done
    rm -f "$_f"; rmdir $_dir 2>/dev/null
    if grep -q '"status":"SUCCESS"' "$_out" 2>/dev/null; then
        log "apps: installer said: SUCCESS"
        return 0
    fi
    log "apps: installer said: $(tr -d '\n' < "$_out" 2>/dev/null | cut -c1-300)"
    return 1
}

# A staged ipk whose bytes changed under an unchanged file name: the stock
# preload pass compares versions and will never touch it. Reinstall it. A changed file name is
# a new version, and the preload pass's own business.
step_apps() {
    _bad=0
    touch $APPLIED 2>/dev/null
    for _ipk in $(find /usr/palm/ipkgs -type f -name '*.ipk' 2>/dev/null); do
        _rel=${_ipk#/usr/palm/ipkgs/}
        _old=$(awk -v p="$_rel" '$1 == "I" && $3 == p { print $2 }' $LISTS/from-*.list 2>/dev/null)
        [ -n "$_old" ] || continue
        _m=$(md5of "$_ipk")
        echo "$_old" | grep -q "^$_m\$" && continue
        grep -q "^$_m " $APPLIED 2>/dev/null && continue
        _ctl=$(ar p "$_ipk" control.tar.gz 2>/dev/null | tar xzOf - ./control 2>/dev/null)
        [ -n "$_ctl" ] || _ctl=$(ar p "$_ipk" control.tar.gz 2>/dev/null | tar xzOf - control 2>/dev/null)
        _pkg=$(echo "$_ctl" | sed -n 's/^Package: *//p' | head -1)
        _ver=$(echo "$_ctl" | sed -n 's/^Version: *//p' | head -1)
        _inst=$(installed_version "$_pkg")
        if [ -z "$_pkg" ] || [ -z "$_inst" ]; then
            log "apps: ${_pkg:-$_rel} is not installed -- left alone"
            continue
        fi
        # Ours to replace when it is recorded under the staged file's version, or
        # under a version no higher than the one the staged app itself declares
        # (ce-preload-versions records that one; so does the feed's copy of the
        # same release). A higher version is the owner's newer install.
        _own=$(ar p "$_ipk" data.tar.gz 2>/dev/null | tar xzOf - "./usr/palm/applications/$_pkg/appinfo.json" 2>/dev/null \
               | sed -n 's/.*"version"[^"]*"\([^"]*\)".*/\1/p' | head -1)
        if [ "$_inst" != "$_ver" ] && ! { [ -n "$_own" ] && ver_le "$_inst" "$_own"; }; then
            log "apps: $_pkg is at $_inst, the image stages $_ver (${_own:-?}) -- left alone"
            continue
        fi
        if app_matches_ipk "$_ipk"; then
            echo "$_m $_pkg" >> $APPLIED
            log "apps: $_pkg already matches the staged ipk"
            continue
        fi
        # ipkg will not install over a higher recorded version, and the app may be
        # recorded under its real one (ce-preload-versions) or be the feed's copy
        # of this release. Seen on a TouchPad: SUCCESS from the installer, and
        # the old files still there. So record the staged file's version first;
        # ce-preload-versions raises it again afterwards.
        if [ "$_inst" != "$_ver" ]; then
            awk -v p="$_pkg" -v v="$_ver" '$1 == "Package:" { on = ($2 == p) }
                on && $1 == "Version:" { print "Version: " v; on = 0; next } { print }' \
                $APPS/usr/lib/ipkg/status > $APPS/usr/lib/ipkg/status.ce-new 2>/dev/null \
                && [ -s $APPS/usr/lib/ipkg/status.ce-new ] \
                && mv -f $APPS/usr/lib/ipkg/status.ce-new $APPS/usr/lib/ipkg/status
            rm -f $APPS/usr/lib/ipkg/status.ce-new
        fi
        log "apps: reinstalling $_pkg $_ver from the staged ipk"
        install_ipk "$_ipk"
        if app_matches_ipk "$_ipk"; then
            echo "$_m $_pkg" >> $APPLIED
            touch "$T/apps-changed"
            log "apps: $_pkg reinstalled and verified"
        else
            _bad=$((_bad+1))
            log "apps: $_pkg NOT VERIFIED after the reinstall -- will try next boot"
        fi
    done
    [ $_bad -eq 0 ]
}

# --------------------------------------------------------------- feeds ----
# A 3.1.0 device may run the feed versions of what this image bakes (Videos,
# Calculator, Media TLS). Their postinsts changed / and kept the stock files
# beside the new ones; their prerms would put those stock files back over the
# baked ones. Make a later removal in Preware harmless, drop the backups and
# the shadowing cryptofs copies, and add the status entries a flash seeds.
baked_version() {     # the version preware-seed.sh records for a baked package
    awk -v p="$1" '/echo "Package: / { on = ($3 == p "\"") } on && /echo "Version: / { v = $3; sub(/"$/, "", v); print v; exit }' \
        /usr/palm/ce-seed/preware-seed.sh 2>/dev/null
}

# Dotted numbers, field by field. Not `ipkg compare_versions`: on the device it
# exits 1 for true and 0 for false, and prints an error either way.
ver_le() {
    awk -v a="$1" -v b="$2" 'BEGIN {
        if (a !~ /^[0-9]+(\.[0-9]+)*$/ || b !~ /^[0-9]+(\.[0-9]+)*$/) exit 1
        n = split(a, x, "."); m = split(b, y, ".")
        for (i = 1; i <= (n > m ? n : m); i++) {
            if (x[i] + 0 < y[i] + 0) exit 0
            if (x[i] + 0 > y[i] + 0) exit 1
        }
        exit 0 }'
}

appinfo_version() {
    sed -n 's/.*"version"[^"]*"\([^"]*\)".*/\1/p' "$1/appinfo.json" 2>/dev/null | head -1
}

# Is $1 a file this image ships, as shipped? Every rootfs file is in some
# package's md5sums ("md5 *./path"): the stock owner's, rewritten when CE
# replaced the file, or org.webosarchive.ce-files.md5sums for CE's own.
image_owns() {
    _want=$(cat /usr/lib/ipkg/info/*.md5sums 2>/dev/null | awk -v p="*.$1" '$2 == p { print $1; exit }')
    [ -n "$_want" ] && [ "$(md5of "$1")" = "$_want" ]
}

# Emoji for webOS (org.webosarchive.emoji, feed): its postinst records in its
# state file what it changed (webkit=patched, font=installed) and its prerm
# undoes exactly that. Once this image ships the same WebKit and font, those
# records point at the image's own files: removing the package in Preware would
# put the stock WebKit bytes back and delete the image's CE-Emoji.ttf, and the
# image would lose emoji. Seen on a 3.1.0 daily driver whose files were already
# byte-identical to 3.2.0's. Drop each record whose file is now the image's.
# The Bluetooth gamepad package (Preware, org.webosarchive.btgamepad) saved the
# image's own shim when it was installed over an image that bakes one, and its
# prerm copies that saved shim back when the package is removed. After an
# update the saved copy is the OLD image's: on 3.2.0 -> 3.3.0, removing the
# package would put 3.2.0's 1.1.0 shim over 3.3.0's 1.3.0. Make the saved copy
# this image's (its md5 is in the image's own md5sums, and the payload has
# just written it to /usr/lib).
feed_btgamepad() {
    _img=/var/palm/org.webosarchive.btgamepad/libpmbtgamepad.so.image
    [ -f $_img ] || return 0
    _want=$(awk '$2 == "*./usr/lib/libpmbtgamepad.so" { print $1 }' \
            /usr/lib/ipkg/info/org.webosarchive.ce-files.md5sums 2>/dev/null)
    [ -n "$_want" ] || return 0
    [ "$(md5of $_img)" = "$_want" ] && return 0
    if [ "$(md5of /usr/lib/libpmbtgamepad.so)" != "$_want" ]; then
        log "feeds: the gamepad package's saved shim is not this image's, and /usr/lib's is not either -- left alone"
        return 0
    fi
    if cp -f /usr/lib/libpmbtgamepad.so $_img.new && [ "$(md5of $_img.new)" = "$_want" ]; then
        mv -f $_img.new $_img
        log "feeds: the gamepad package's saved shim is now this image's (removing the package keeps it)"
        return 0
    fi
    rm -f $_img.new
    log "feeds: could not refresh the gamepad package's saved shim -- will try next boot"
    return 1
}

feed_emoji() {
    _st=/var/palm/org.webosarchive.emoji.state
    _font=/usr/share/fonts/CE-Emoji.ttf
    [ -f $_st ] || return 0
    if grep -q '^webkit=' $_st && image_owns /usr/lib/libWebKitLuna.so; then
        grep -v '^webkit=' $_st > $_st.ce-new; mv -f $_st.ce-new $_st
        log "feeds: Emoji for webOS no longer owns libWebKitLuna.so (this image ships it)"
    fi
    if grep -q '^font=' $_st && image_owns $_font; then
        grep -v '^font=' $_st > $_st.ce-new; mv -f $_st.ce-new $_st
        if [ -f $_font.emoji-orig ]; then     # its backup of an older font
            rootfs_rw
            rm -f $_font.emoji-orig
            rootfs_ro
        fi
        log "feeds: Emoji for webOS no longer owns CE-Emoji.ttf (this image ships it)"
    fi
    # An empty record: its prerm exits at once ([ -f STATE ] || exit 0).
    [ -s $_st ] || rm -f $_st
    return 0
}

step_feeds() {
    _info=$APPS/usr/lib/ipkg/info
    # Only a feed copy that is this image's version or older: a newer one the
    # owner installed later is theirs.
    for _pkg in com.palm.app.videos com.palm.app.calculator org.webosarchive.media-tls13; do
        # any of them (ls fails when one is missing, which hid Media TLS's prerm)
        _any=0
        for _f in prerm postinst postrm list; do [ -e "$_info/$_pkg.$_f" ] && _any=1; done
        [ $_any = 1 ] || continue
        _bv=$(baked_version $_pkg); _iv=$(installed_version $_pkg)
        [ -n "$_bv" ] && [ -n "$_iv" ] && ver_le "$_iv" "$_bv" || continue
        rm -f $_info/$_pkg.prerm $_info/$_pkg.postinst $_info/$_pkg.postrm $_info/$_pkg.list
        log "feeds: $_pkg $_iv from the feed is now the baked one; its remove scripts are gone"
    done
    for _app in com.palm.app.videos com.palm.app.calculator; do
        [ -d /usr/palm/applications/$_app ] && [ -d $APPS/usr/palm/applications/$_app ] || continue
        _bv=$(appinfo_version /usr/palm/applications/$_app)
        _cv=$(appinfo_version $APPS/usr/palm/applications/$_app)
        [ -n "$_bv" ] && [ -n "$_cv" ] && ver_le "$_cv" "$_bv" || continue
        rm -rf $APPS/usr/palm/applications/$_app $APPS/usr/palm/packages/$_app
        # The package can go by the app's id, which is not always the folder's
        # name (Calculator: folder com.palm.app.calculator, id com.palm.calculator).
        # Seen on a TouchPad: that package folder, its manifest and its scripts
        # folder were left behind.
        _id=$(sed -n 's/.*"id"[^"]*"\([A-Za-z0-9._-]*\)".*/\1/p' /usr/palm/applications/$_app/appinfo.json 2>/dev/null | head -1)
        for _n in $_app $_id; do
            [ -n "$_n" ] || continue
            rm -rf "$APPS/usr/palm/packages/$_n" "$APPS/.scripts/$_n"
            rm -f "$_info/$_n.pmmanifest"
        done
        # Its status entry stays, as a flash seeds one, at the baked version;
        # its file list and scripts describe files that are gone.
        rm -f $_info/$_app.list $_info/$_app.prerm $_info/$_app.postinst $_info/$_app.postrm
        awk -v p="$_app" -v v="$_bv" '$1 == "Package:" { on = ($2 == p) }
            on && $1 == "Version:" { print "Version: " v; next } { print }' \
            $APPS/usr/lib/ipkg/status > $APPS/usr/lib/ipkg/status.ce-new 2>/dev/null \
            && [ -s $APPS/usr/lib/ipkg/status.ce-new ] \
            && mv -f $APPS/usr/lib/ipkg/status.ce-new $APPS/usr/lib/ipkg/status
        rm -f $APPS/usr/lib/ipkg/status.ce-new
        touch "$T/apps-changed"
        log "feeds: removed the cryptofs copy of $_app ($_cv) that the baked $_bv shadows"
    done
    feed_emoji
    _fb=0; feed_btgamepad || _fb=1
    rm -f $APPS/usr/palm/applications/com.palm.app.photos/source/*.webosce-orig 2>/dev/null
    _left=$(ls /usr/lib/gstreamer-0.10/*.webosce-orig \
               /usr/palm/applications/com.palm.app.videoplayer/*.webosce-orig \
               /usr/palm/applications/com.palm.app.videoplayer/*/*.webosce-orig \
               /usr/palm/applications/com.palm.app.videoplayer/*/*/*.webosce-orig 2>/dev/null)
    if [ -n "$_left" ]; then
        rootfs_rw
        rm -f $_left
        rootfs_ro
        log "feeds: removed the feed postinsts' backups of stock files from /"
    fi
    # The entries a flash seeds, and only those: the part of preware-seed.sh
    # after the feed configuration, which adds each one only when absent.
    sed -n '/^if ! grep -q "\^Package: /,$p' /usr/palm/ce-seed/preware-seed.sh > "$T/stanzas.sh" 2>/dev/null
    if [ -s "$T/stanzas.sh" ] && [ -f $APPS/usr/lib/ipkg/status ]; then
        APPS=$APPS sh "$T/stanzas.sh" >> "$LOG" 2>&1
    else
        log "feeds: status entries not checked (no seed script section, or no status file)"
    fi
    return $_fb
}

# ----------------------------------------------------------------- gst ----
step_gst() {
    rm -f /var/home/*/.gstreamer-0.10/registry.*.bin 2>/dev/null
    return 0
}

# --------------------------------------------------------------- media ----
# The customization copy runs once per flash, so an updated device never gets
# a newly staged wallpaper. Copy what is missing. The staged copies stay: a
# Full Erase copies from them (issue #14; the payload restores them on a 3.1.0
# device whose reclaim job had removed them). Nobody's wallpaper is changed.
step_media() {
    _stage=/usr/lib/luna/customization/copy_binaries/media/internal
    [ -d $_stage ] || return 0
    grep -q " /media/internal " /proc/mounts || { log "media: /media/internal not mounted -- later"; return 1; }
    _bad=0
    # hp.tar's ringtones have spaces in their names ("Rain Dance (short).mp3"):
    # split find's output on newlines only.
    _ifs=$IFS
    IFS='
'
    for _src in $(find $_stage -type f 2>/dev/null); do
        _dst=/media/internal/${_src#$_stage/}
        [ -e "$_dst" ] && continue
        mkdir -p "$(dirname "$_dst")" 2>/dev/null
        cp "$_src" "$_dst" 2>/dev/null
        cmp -s "$_src" "$_dst" || { _bad=$((_bad+1)); log "media: FAILED to copy ${_src#$_stage/}"; }
    done
    IFS=$_ifs
    [ $_bad -eq 0 ] || return 1
    rm -f $PREFS/ce-customization-media-reclaimed /var/log/ce-reclaim-customization-media.log
    log "media: staged media copied; the staged copies stay for a Full Erase"
    return 0
}

# ------------------------------------------------------------- cleanup ----
# What the update itself leaves behind: the update ramdisk in /boot (9.6 MB of
# a 31 MB partition) and the payload where it was staged. Only after an update
# that the updater recorded as done, and never while one is armed.
step_cleanup() {
    _sess=/var/lib/software/SessionFiles
    [ -f /var/lib/software/updating ] && return 0
    [ "$(readlink /boot/uImage 2>/dev/null)" = update-uimage ] && return 0
    if [ -f /boot/update-uimage ]; then
        if mount -o remount,rw /boot 2>/dev/null; then
            rm -f /boot/update-uimage
            sync
            mount -o remount,ro /boot 2>/dev/null
        fi
        if [ -f /boot/update-uimage ]; then
            log "cleanup: could not remove /boot/update-uimage -- will try next boot"
            return 1
        fi
        log "cleanup: removed the update ramdisk from /boot"
    fi
    [ -f $_sess/update_list.txt ] && [ "$(head -1 $_sess/update_status.txt 2>/dev/null)" = 0 ] || return 0
    _left=0
    for _p in $(grep '^/media/internal/.*/org\.webosarchive\.ce-ota-[^/]*\.ipk$' $_sess/update_list.txt 2>/dev/null); do
        grep -q " /media/internal " /proc/mounts || { log "cleanup: /media/internal not mounted -- later"; return 1; }
        [ -f "$_p" ] || continue
        rm -f "$_p"
        if [ -f "$_p" ]; then _left=$((_left+1)); else log "cleanup: removed the installed payload $_p"; fi
    done
    [ $_left -eq 0 ]
}

# -------------------------------------------------------------- kernel ----
# The UberKernel Audio Test package (Preware, org.webosarchive.kernels.
# uberkernel-tpce-audiotest) backed up the kernel it replaced, and its prerm
# copies that backup back when the package is removed while its own kernel is
# in /boot. An update that brings a kernel makes the backup stale: 3.3.0's
# kernel is byte for byte the test package's, so removing the package after
# the update would put the old kernel back and lose the audio fix. Once the
# running kernel is not the backed-up one, drop the backup; the prerm then
# keeps the current kernel (it checks for exactly that). The package record
# stays, and removing it in Preware is harmless.
step_kernel() {
    _bak=/var/palm/org.webosarchive.kernels.uberkernel-tpce-audiotest
    [ -d $_bak ] || return 0
    _cur=$(md5of /boot/uImage-2.6.35-palm-tenderloin)
    [ -n "$_cur" ] || return 0
    for _f in $_bak/*; do
        [ -f "$_f" ] && [ "$(md5of "$_f")" = "$_cur" ] && return 0     # the backup IS the kernel
    done
    rm -rf $_bak
    [ -d $_bak ] && { log "kernel: could not remove the audio test package's stale backup"; return 1; }
    log "kernel: removed the audio test package's backup of the old kernel (removing the package now keeps this kernel)"
    return 0
}

# ---------------------------------------------------------------- main ----
step_logo

if [ "$(cat $FLAG 2>/dev/null)" != "$MARK" ]; then
    if ! cryptofs_writable; then
        log "$MARK: cryptofs not writable -- will try next boot"
        exit 0
    fi
    log "$MARK: finishing the update"
    _fail=0
    step_seed  || _fail=$((_fail+1))
    step_apps  || _fail=$((_fail+1))
    # the installer has just recorded the staged files' versions again
    [ -x /usr/palm/ce-seed/ce-preload-versions.sh ] && sh /usr/palm/ce-seed/ce-preload-versions.sh finish
    step_feeds || _fail=$((_fail+1))
    step_gst   || _fail=$((_fail+1))
    step_media || _fail=$((_fail+1))
    step_kernel || _fail=$((_fail+1))
    step_cleanup || _fail=$((_fail+1))
    if [ $_fail -eq 0 ]; then
        echo "$MARK" > $FLAG
        log "$MARK: finished and verified"
    else
        log "$MARK: $_fail step(s) not verified -- NOT flagging, will try next boot"
    fi
    [ -f "$T/apps-changed" ] && log "apps changed: the installer closes an app it replaces; anything else running keeps its old code until Luna restarts"
fi
exit 0
