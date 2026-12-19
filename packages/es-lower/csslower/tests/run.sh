#!/bin/sh
# Golden tests for csslower (host build: ./build.sh --host).
H=$(cd "$(dirname "$0")/.." && pwd)/target/x86_64-unknown-linux-gnu/release/csslower
pass=0; fail=0
grep -v '^#' "$(dirname "$0")/cases.txt" | while IFS= read -r line; do
  [ -n "$line" ] || continue
  in=${line%% ==> *}; want=${line#* ==> }
  got=$(printf "%s" "$in" | "$H" | sed -e "/@@eslvars@@/,\$d" -e "/@@eslrt@@/,\$d")
  if [ "$got" = "$want" ]; then echo "ok   $in"; else echo "FAIL $in"; echo "     want $want"; echo "     got  $got"; fi
done
