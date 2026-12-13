#!/bin/sh
# ce-eslower-seed: unpack es-lower's helpers from the rootfs seed into cryptofs.
#
# The rootfs holds only xz-compressed copies (/usr/palm/eslower/seed, ~3.6 MB);
# the helpers (eslower 9 MB, csslower 4 MB, polyfill.js) and the cache live in
# /media/cryptofs/eslower. A fresh flash, a Full Erase and an OTA all leave
# cryptofs without the current copy, so this runs every boot and compares
# VERSION (a content hash written by make-seed.sh); when it matches it only
# stats a few files.
#
# Rules learned on other CE cryptofs jobs (bake.py, ce-cryptofs-seed):
# cryptofs is in /proc/mounts ~100 s before it accepts writes, so probe with a
# real write; never record success without checking the files; log everything.
# BrowserServer passes pages through untouched while the helpers are missing.
# cryptofs has no owners (everything is 777), so there is nothing to chown.

SEED=/usr/palm/eslower/seed
HOME_DIR=/media/cryptofs/eslower
LOG=/var/log/ce-eslower-seed.log
log() { echo "$(date 2>/dev/null) $*" >> "$LOG" 2>/dev/null; }

[ -f "$SEED/VERSION" ] || { log "no seed in the image"; exit 0; }
want=$(cat "$SEED/VERSION")

current() {
    [ "$(cat "$HOME_DIR/VERSION" 2>/dev/null)" = "$want" ] || return 1
    for f in eslower csslower; do [ -x "$HOME_DIR/$f" ] || return 1; done
    [ -s "$HOME_DIR/polyfill.js" ]
}

# wait (up to ~10 min) for cryptofs to be mounted AND writable
i=0
while :; do
    if grep -q " /media/cryptofs " /proc/mounts; then
        current && exit 0
        mkdir -p "$HOME_DIR" 2>/dev/null && : > "$HOME_DIR/.probe" 2>/dev/null \
            && rm -f "$HOME_DIR/.probe" && break
    fi
    i=$((i+1))
    [ $i -lt 120 ] || { log "cryptofs not writable after 10 minutes; next boot"; exit 0; }
    sleep 5
done

log "unpacking $want (had: $(cat "$HOME_DIR/VERSION" 2>/dev/null || echo none))"
rm -f "$HOME_DIR/VERSION"
ok=1
for f in eslower csslower polyfill.js; do
    # /usr/bin/xz is a minimal decoder: stdin to stdout, no options
    if xz < "$SEED/$f.xz" > "$HOME_DIR/$f.new" 2>>"$LOG"; then
        case $f in *.js) chmod 644 "$HOME_DIR/$f.new" ;; *) chmod 755 "$HOME_DIR/$f.new" ;; esac
        # rename, never overwrite: BrowserServer may be running the old helper
        mv -f "$HOME_DIR/$f.new" "$HOME_DIR/$f" || ok=0
    else
        log "xz failed for $f"; rm -f "$HOME_DIR/$f.new"; ok=0
    fi
done
# check what landed against the seed's own checksums
if [ $ok = 1 ] && (cd "$HOME_DIR" && md5sum -c "$SEED/MD5SUMS" >> "$LOG" 2>&1); then
    # new helpers: old cache entries can't be hit again (the key includes the
    # helper), so drop them to free the space now
    rm -rf "$HOME_DIR/cache"
    mkdir -p "$HOME_DIR/cache"
    echo "$want" > "$HOME_DIR/VERSION"
    log "unpacked $want"
else
    log "unpack FAILED; BrowserServer stays in pass-through until the next try"
fi
exit 0
