#!/bin/sh
# install-dev.sh <nduid> [--remove]
# Dev install of es-lower on a TouchPad over novacom (not for daily drivers), laid
# out exactly as the image ships it (package/make-seed.sh): on the rootfs only the
# shim, the xz seed, seed.sh and the ce-eslower-seed job, plus LD_PRELOAD in the
# BrowserServer job; the job then unpacks the helpers into /media/cryptofs/eslower.
# --remove puts the stock upstart job back and deletes all of it, cryptofs too.
# Build first: lower/build.sh, csslower/build.sh, shim/build.sh,
# (cd polyfill && node build.js).
set -e
DEV=$1
[ -n "$DEV" ] || { sed -n '2,9p' "$0"; exit 2; }
HERE=$(cd "$(dirname "$0")/.." && pwd)
N="novacom -d $DEV"
run() { $N run file:///bin/sh; }

if [ "$2" = "--remove" ]; then
    run <<'X'
stop browserserver >/dev/null 2>&1
mount -o remount,rw /
sed -i 's# /usr/lib/eslshim.so##; /mkdir -p \/var\/cache\/eslower/d' /etc/event.d/browserserver
rm -rf /usr/lib/eslshim.so /usr/palm/eslower /etc/event.d/ce-eslower-seed
sync; mount -o remount,ro /
rm -rf /var/cache/eslower /media/cryptofs/eslower
start browserserver >/dev/null 2>&1
grep -n "LD_PRELOAD\|exec /usr/bin/BrowserServer" /etc/event.d/browserserver
X
    exit 0
fi

T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
"$HERE/package/make-seed.sh" "$T/root" >/dev/null
(cd "$T/root" && tar czf "$T/root.tgz" .)
$N put file:///tmp/eslower-root.tgz < "$T/root.tgz"
run <<'X'
stop browserserver >/dev/null 2>&1
mount -o remount,rw /
rm -rf /tmp/eslower-root && mkdir -p /tmp/eslower-root && tar xzf /tmp/eslower-root.tgz -C /tmp/eslower-root
# Never overwrite a file in place: a process that has it mapped (a running
# BrowserServer) crashes in ld.so on its next symbol lookup. Copy beside it, then
# rename, so running processes keep the old inode.
put() { cp "/tmp/eslower-root$1" "$1.new" && chmod "$2" "$1.new" && mv -f "$1.new" "$1"; }
# the dev layout before the cryptofs move kept the helpers on / and the cache in /var
rm -rf /usr/palm/eslower /var/cache/eslower
mkdir -p /usr/palm/eslower/seed
put /usr/lib/eslshim.so 755
put /usr/palm/eslower/seed.sh 755
for f in eslower.xz csslower.xz polyfill.js.xz MD5SUMS VERSION; do put /usr/palm/eslower/seed/$f 644; done
put /etc/event.d/ce-eslower-seed 644
F=/etc/event.d/browserserver
grep -q eslshim.so $F || sed -i 's#export LD_PRELOAD="/usr/lib/libptmalloc3.so"#export LD_PRELOAD="/usr/lib/libptmalloc3.so /usr/lib/eslshim.so"#' $F
sed -i '/mkdir -p \/var\/cache\/eslower/d' $F
sync; mount -o remount,ro /
rm -rf /tmp/eslower-root /tmp/eslower-root.tgz
# what the boot job would do now
/bin/sh /usr/palm/eslower/seed.sh
start browserserver >/dev/null 2>&1
grep -n "LD_PRELOAD\|eslower\|exec /usr/bin/BrowserServer" $F
tail -3 /var/log/ce-eslower-seed.log
X
echo "installed; log: /media/cryptofs/eslower/eslower.log; off switch: touch /media/cryptofs/eslower/off"
