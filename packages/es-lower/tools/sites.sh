#!/bin/bash
# sites.sh <nduid> <on|off|cssoff> <outdir> <wait-seconds> url...
# Loads each URL in the TouchPad browser with the shim on or off (the
# /media/cryptofs/eslower/off switch), saves a screenshot per load (<nn>-<mode>.png)
# and the shim log (log-<mode>.txt, one "---- MARK <mode> <nn> <url>" line per load).
# Run it once off and once on, then compare. Closes browser cards between loads.
set -e
DEV=$1; mode=$2; out=$3; wait=$4; shift 4
[ -n "$wait" ] || { sed -n '2,7p' "$0"; exit 2; }
N="novacom -d $DEV"
run() { $N run file:///bin/sh; }
mkdir -p "$out"
case $mode in
  off) echo "touch /media/cryptofs/eslower/off" | run ;;
  cssoff) echo "rm -f /media/cryptofs/eslower/off; touch /media/cryptofs/eslower/cssoff" | run ;;
  *) echo "rm -f /media/cryptofs/eslower/off /media/cryptofs/eslower/cssoff" | run ;;
esac
i=0
for url in "$@"; do
  i=$((i+1)); tag=$(printf "%02d" $i)
  run <<X >/dev/null
for p in \$(luna-send -n 1 palm://com.palm.applicationManager/running '{}' </dev/null | tr '{' '\n' | grep '"com.palm.app.browser"' | sed 's/.*"processid": "\([0-9]*\)".*/\1/'); do luna-send -n 1 palm://com.palm.applicationManager/close "{\"processId\":\"\$p\"}" </dev/null; done
sleep 2
echo "---- MARK $mode $tag $url" >> /media/cryptofs/eslower/eslower.log
chown luna:luna /media/cryptofs/eslower/eslower.log 2>/dev/null
luna-send -n 1 palm://com.palm.display/control/setState '{"state":"on"}' </dev/null
luna-send -n 1 palm://com.palm.applicationManager/open '{"target":"$url"}' </dev/null
X
  sleep "$wait"
  echo 'luna-send -n 1 palm://com.palm.systemmanager/takeScreenShot "{\"file\":\"/media/internal/esl-shot.png\"}" </dev/null >/dev/null' | run
  $N get file:///media/internal/esl-shot.png > "$out/$tag-$mode.png"
  echo 'rm -f /media/internal/esl-shot.png' | run
  echo "$tag $mode $url"
done
echo 'cat /media/cryptofs/eslower/eslower.log' | run > "$out/log-$mode.txt"
