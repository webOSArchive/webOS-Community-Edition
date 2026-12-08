#!/bin/bash
# Builds the "UberKernel (TouchPad CE) Audio Test" feed ipk from packages/uberkernel-audiotest.
#
#   scripts/uberkernel-audiotest.sh
#     -> build/work/ipk/org.webosarchive.kernels.uberkernel-tpce-audiotest_<VERSION>_armv7.ipk
#
# Kernel: UberKernel tag uber-3.0.5-93 (the kernel CE bakes from AddToImage/PatchOrReplace),
# with packages/uberkernel-audiotest/kernel/*.patch, built with the PDK's gcc 4.3.3 and the
# shipped kernel's own config. Only uImage changes: the audio drivers are built in and
# CONFIG_MODVERSIONS is off, so the shipped modules still match.
#
# Needs: /opt/PalmPDK/arm-gcc (gcc 4.3.3; the original Sourcery 2009q1 knows -mtune=cortex-a9,
# this one does not, so the tune is cortex-a8: scheduling only).
set -e
ROOT=$(cd "$(dirname "$0")/.." && pwd)
SRC=$ROOT/packages/uberkernel-audiotest
PKG=org.webosarchive.kernels.uberkernel-tpce-audiotest
VER=$(cat "$SRC/VERSION")
OUT=$ROOT/build/work/ipk
IPK=$OUT/${PKG}_${VER}_armv7.ipk
W=$ROOT/build/work/uberkernel-audiotest
KSRC=$W/webos-uber-kernel
KOBJ=$W/obj
UBER_IPK=$ROOT/AddToImage/PatchOrReplace/org.webosinternals.kernels.uber-kernel-touchpad_3.0.5-93_arm.ipk
PDK=${PDK_GCC:-/opt/PalmPDK/arm-gcc/bin}

mkdir -p "$W" "$OUT"

# the shipped UberKernel: its config, and its uImage md5 (what the postinst may replace)
rm -rf "$W/uber"; mkdir -p "$W/uber"
(cd "$W/uber" && ar x "$UBER_IPK" data.tar.gz && tar xzf data.tar.gz)
UB=$W/uber/usr/palm/applications/org.webosinternals.kernels.uber-kernel-touchpad/additional_files/boot
UBER_MD5=$(md5sum "$UB/uImage-2.6.35-palm-tenderloin" | cut -d' ' -f1)

# source: a clean checkout of the tag, patches applied
if [ ! -d "$KSRC/.git" ]; then
    git clone -q --depth 1 --branch uber-3.0.5-93 https://github.com/rwhitby/webos-uber-kernel.git "$KSRC"
fi
git -C "$KSRC" checkout -q -f uber-3.0.5-93 && git -C "$KSRC" clean -qfdx
for p in "$SRC"/kernel/*.patch; do git -C "$KSRC" apply "$p"; done

mkdir -p "$KOBJ"; cp "$UB/config-2.6.35-palm-tenderloin" "$KOBJ/.config"
export PATH=$PDK:$PATH
F="-fgcse-lm -fgcse-sm -fsched-spec-load -fforce-addr -ffast-math -fsingle-precision-constant -mtune=cortex-a8 -mfpu=neon -ftree-vectorize -funswitch-loops"
M=(make -C "$KSRC" O="$KOBJ" ARCH=arm CROSS_COMPILE=arm-none-linux-gnueabi-
   CFLAGS_KERNEL="$F" AFLAGS_KERNEL="$F"
   KBUILD_BUILD_COMPILE_BY=v3.0.5-93-wm8994fll KBUILD_BUILD_COMPILE_HOST=org.webosarchive.kernels)
yes "" | "${M[@]}" oldconfig > "$W/oldconfig.log" 2>&1
diff <(grep '^CONFIG' "$UB/config-2.6.35-palm-tenderloin") <(grep '^CONFIG' "$KOBJ/.config") ||
    { echo "config drifted from the shipped kernel"; exit 1; }
"${M[@]}" -j"$(nproc)" zImage > "$W/build.log" 2>&1 || { tail -20 "$W/build.log"; exit 1; }
strings "$KOBJ/vmlinux" | grep -q "FLL%d stopped" || { echo "patch not in the build"; exit 1; }

rm -rf "$W/data" "$W/ctl" "$W/ipk"
D=$W/data/usr/palm/webosarchive/$PKG
mkdir -p "$D" "$W/ctl" "$W/ipk"
python3 - "$KOBJ/arch/arm/boot/zImage" "$D/uImage" <<'PY'
# legacy U-Boot header, same fields as the shipped uImage (ARM Linux kernel, uncompressed
# payload = zImage, load/entry 0x40208000)
import struct, sys, time, zlib
d = open(sys.argv[1], 'rb').read()
name = b'Linux-2.6.35-palm-tenderloin'.ljust(32, b'\0')
h = struct.pack('>7I4B', 0x27051956, 0, int(time.time()), len(d), 0x40208000, 0x40208000,
                zlib.crc32(d) & 0xffffffff, 5, 2, 2, 0) + name
h = h[:4] + struct.pack('>I', zlib.crc32(h) & 0xffffffff) + h[8:]
open(sys.argv[2], 'wb').write(h + d)
PY
NEW_MD5=$(md5sum "$D/uImage" | cut -d' ' -f1)
install -m 644 "$KOBJ/System.map" "$D/System.map-2.6.35-palm-tenderloin"
install -m 644 "$SRC"/kernel/*.patch "$D/"

(cd "$W/data" && tar --owner=0 --group=0 -czf "$W/ipk/data.tar.gz" ./usr)
sed "s/@VERSION@/$VER/; s/@EPOCH@/$(date +%s)/" "$SRC/control" > "$W/ctl/control"
echo "Installed-Size: $(du -sk "$W/data" | cut -f1)" >> "$W/ctl/control"
for s in postinst prerm; do
    sed "s/@UBER_MD5@/$UBER_MD5/; s/@NEW_MD5@/$NEW_MD5/" "$SRC/$s" > "$W/ctl/$s"
    chmod 755 "$W/ctl/$s"; sh -n "$W/ctl/$s"
done
(cd "$W/ctl" && tar --owner=0 --group=0 -czf "$W/ipk/control.tar.gz" ./control ./postinst ./prerm)
printf '2.0\n' > "$W/ipk/debian-binary"
rm -f "$IPK"
(cd "$W/ipk" && ar rc "$IPK" debian-binary control.tar.gz data.tar.gz)
strings "$KOBJ/vmlinux" | grep -m1 '^Linux version 2'
echo "uber md5 $UBER_MD5 -> test kernel md5 $NEW_MD5"
echo "feed ipk: $IPK" && ls -la "$IPK"
