#!/bin/sh
# make-seed.sh OUTDIR: the rootfs part of es-lower, from the built pieces.
#   OUTDIR/usr/lib/eslshim.so
#   OUTDIR/usr/palm/eslower/seed.sh
#   OUTDIR/usr/palm/eslower/seed/{eslower,csslower,polyfill.js}.xz MD5SUMS VERSION
#   OUTDIR/etc/event.d/ce-eslower-seed
# VERSION is a content hash, not a release number: the seed job unpacks again
# whenever it changes.
set -e
HERE=$(cd "$(dirname "$0")/.." && pwd)
OUT=$1; [ -n "$OUT" ] || { echo "usage: $0 OUTDIR" >&2; exit 2; }
E=$HERE/lower/target/armv7-unknown-linux-musleabihf/release/eslower
C=$HERE/csslower/target/armv7-unknown-linux-musleabihf/release/csslower
P=$HERE/polyfill/polyfill.js
S=$HERE/shim/eslshim.so
for f in "$E" "$C" "$P" "$S"; do [ -s "$f" ] || { echo "missing $f (build it first)" >&2; exit 1; }; done
rm -rf "$OUT"
mkdir -p "$OUT/usr/lib" "$OUT/usr/palm/eslower/seed" "$OUT/etc/event.d"
install -m 755 "$S" "$OUT/usr/lib/eslshim.so"
install -m 755 "$HERE/package/seed.sh" "$OUT/usr/palm/eslower/seed.sh"
install -m 644 "$HERE/package/ce-eslower-seed.job" "$OUT/etc/event.d/ce-eslower-seed"
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
cp "$E" "$T/eslower"; cp "$C" "$T/csslower"; cp "$P" "$T/polyfill.js"
(cd "$T" && md5sum eslower csslower polyfill.js > MD5SUMS)
# The device /usr/bin/xz is xz-embedded's mini decoder: stdin to stdout, no
# options, CRC32 checks only, a preallocated dictionary (1 MiB is safe; 2 MiB
# decoded too, more is untested).
for f in eslower csslower polyfill.js; do
    xz -c --check=crc32 --lzma2=preset=9e,dict=1MiB "$T/$f" > "$OUT/usr/palm/eslower/seed/$f.xz"
done
cp "$T/MD5SUMS" "$OUT/usr/palm/eslower/seed/MD5SUMS"
sha256sum "$T/MD5SUMS" | cut -c1-16 > "$OUT/usr/palm/eslower/seed/VERSION"
chmod 644 "$OUT/usr/palm/eslower/seed/"*
du -sk "$OUT" | awk '{print "rootfs footprint: " $1 " KB"}'
