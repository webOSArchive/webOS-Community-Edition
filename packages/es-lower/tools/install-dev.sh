#!/bin/sh
# install-dev.sh <nduid> [--remove]
# Dev install of es-lower on a TouchPad over novacom (not for daily drivers):
#   /usr/lib/eslshim.so, /usr/palm/eslower/{eslower,csslower,polyfill.js}, and the
#   BrowserServer upstart job gets the shim in LD_PRELOAD plus the cache dir.
# --remove puts the stock upstart job back and deletes the files and the cache.
# Build first: lower/build.sh, shim/build.sh, (cd polyfill && node build.js).
set -e
DEV=$1
[ -n "$DEV" ] || { sed -n '2,8p' "$0"; exit 2; }
HERE=$(cd "$(dirname "$0")/.." && pwd)
N="novacom -d $DEV"
run() { $N run file:///bin/sh; }

if [ "$2" = "--remove" ]; then
    run <<'X'
stop browserserver >/dev/null 2>&1
mount -o remount,rw /
sed -i 's# /usr/lib/eslshim.so##; /mkdir -p \/var\/cache\/eslower/d' /etc/event.d/browserserver
rm -rf /usr/lib/eslshim.so /usr/palm/eslower
sync; mount -o remount,ro /
rm -rf /var/cache/eslower
start browserserver >/dev/null 2>&1
grep -n "LD_PRELOAD\|exec /usr/bin/BrowserServer" /etc/event.d/browserserver
X
    exit 0
fi

$N put file:///tmp/eslower < "$HERE/lower/target/armv7-unknown-linux-musleabihf/release/eslower"
$N put file:///tmp/csslower < "$HERE/csslower/target/armv7-unknown-linux-musleabihf/release/csslower"
$N put file:///tmp/polyfill.js < "$HERE/polyfill/polyfill.js"
$N put file:///tmp/eslshim.so < "$HERE/shim/eslshim.so"
run <<'X'
stop browserserver >/dev/null 2>&1
mount -o remount,rw /
mkdir -p /usr/palm/eslower
# Never overwrite a library in place: a process that has it mapped (a running
# BrowserServer) crashes in ld.so on its next symbol lookup. Copy beside it, then
# rename, so running processes keep the old inode.
put() { cp "$1" "$2.new" && chmod "$3" "$2.new" && mv -f "$2.new" "$2" && rm -f "$1"; }
put /tmp/eslower /usr/palm/eslower/eslower 755
put /tmp/csslower /usr/palm/eslower/csslower 755
put /tmp/polyfill.js /usr/palm/eslower/polyfill.js 644
put /tmp/eslshim.so /usr/lib/eslshim.so 755
F=/etc/event.d/browserserver
grep -q eslshim.so $F || sed -i 's#export LD_PRELOAD="/usr/lib/libptmalloc3.so"#export LD_PRELOAD="/usr/lib/libptmalloc3.so /usr/lib/eslshim.so"#' $F
grep -q /var/cache/eslower $F || sed -i 's#^    exec /usr/bin/BrowserServer#    mkdir -p /var/cache/eslower \&\& chown 1000:1000 /var/cache/eslower\n    exec /usr/bin/BrowserServer#' $F
sync; mount -o remount,ro /
start browserserver >/dev/null 2>&1
grep -n "LD_PRELOAD\|eslower\|exec /usr/bin/BrowserServer" $F
X
echo "installed; log: /var/cache/eslower/eslower.log; off switch: touch /var/cache/eslower/off"
