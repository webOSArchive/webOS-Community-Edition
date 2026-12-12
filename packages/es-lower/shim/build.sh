#!/bin/sh
# Builds eslshim.so with the Palm PDK compiler (gcc 4.3.3: the device's libstdc++)
# against Palm's patched V8 2.5.9 headers from the LunaCE staging tree.
set -e
HERE=$(cd "$(dirname "$0")" && pwd)
STAGING=${STAGING:-$HERE/../../../../lunace-build/staging/armv7}
TC=${TC:-/opt/PalmPDK/arm-gcc/bin/arm-none-linux-gnueabi-}
${TC}g++ -O2 -fPIC -shared -Wall -Wno-unused-function -I"$STAGING/usr/include" \
    -o "$HERE/eslshim.so" "$HERE/eslshim.cc" -ldl
${TC}strip "$HERE/eslshim.so"
ls -la "$HERE/eslshim.so"
