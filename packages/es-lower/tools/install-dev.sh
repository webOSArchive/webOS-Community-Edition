#!/bin/sh
# install-dev.sh <nduid> [--remove]
# Dev install of es-lower on a TouchPad over novacom (not for daily drivers):
#   /usr/lib/eslshim.so, /usr/palm/eslower/{eslower,polyfill.js}, and the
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
$N put file:///tmp/polyfill.js < "$HERE/polyfill/polyfill.js"
$N put file:///tmp/eslshim.so < "$HERE/shim/eslshim.so"
run <<'X'
stop browserserver >/dev/null 2>&1
mount -o remount,rw /
mkdir -p /usr/palm/eslower
mv /tmp/eslower /tmp/polyfill.js /usr/palm/eslower/; mv /tmp/eslshim.so /usr/lib/
chmod 755 /usr/palm/eslower/eslower /usr/lib/eslshim.so; chmod 644 /usr/palm/eslower/polyfill.js
F=/etc/event.d/browserserver
grep -q eslshim.so $F || sed -i 's#export LD_PRELOAD="/usr/lib/libptmalloc3.so"#export LD_PRELOAD="/usr/lib/libptmalloc3.so /usr/lib/eslshim.so"#' $F
grep -q /var/cache/eslower $F || sed -i 's#^    exec /usr/bin/BrowserServer#    mkdir -p /var/cache/eslower \&\& chown 1000:1000 /var/cache/eslower\n    exec /usr/bin/BrowserServer#' $F
sync; mount -o remount,ro /
start browserserver >/dev/null 2>&1
grep -n "LD_PRELOAD\|eslower\|exec /usr/bin/BrowserServer" $F
X
echo "installed; log: /var/cache/eslower/eslower.log; off switch: touch /var/cache/eslower/off"
