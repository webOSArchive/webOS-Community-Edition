# Reporting on the audio test kernel

For testers of **UberKernel (TouchPad CE) Audio Test**
(`org.webosarchive.kernels.uberkernel-tpce-audiotest`). It's a test fix for the grainy-audio
bug: all sound on the TouchPad suddenly turns grainy, distorted, tinny or hollow, and stays
that way until audio is restarted.

How the fix works, and how it was tested:
[packages/uberkernel-audiotest/README.md](../packages/uberkernel-audiotest/README.md).

## What to report, even when nothing goes wrong

Once a week:

- how many days you've been on the test kernel;
- whether the grain appeared (it's fine to say "no");
- any **new** audio problem, such as:
  - no sound at all;
  - clicks or pops when sound starts or stops;
  - a delay before sound starts;
  - the microphone not recording;
  - Bluetooth headphones misbehaving more than they used to.

"No problems in 14 days" is a useful report. Before this kernel, the grain usually showed up
within a day of use, often after the TouchPad had been asleep.

## If the grain appears

**Don't restart audio, reboot, or run PulseAudio Restarter yet.** The evidence disappears when
you do. The kernel log also fills up fast (Wi-Fi traffic pushes old lines out), so capture
within a few minutes if you can.

1. Note the time, and what you were doing just before you noticed it (waking the TouchPad,
   plugging in headphones, connecting Bluetooth, a notification, etc.).
2. Keep the bad sound playing if you can (music or a video), and run the capture below.
3. **Optional** (if you're comfortable with it), run the relock test further down, then
   capture again.
4. Now restart audio as you normally would (PulseAudio Restarter, or a restart).
5. Send the report file(s) with your notes from step 1.

If you can't run commands, still report the time and what you were doing. It tells us whether
the fix missed a case.

## Running the capture

You need a command line on the TouchPad from a computer, over USB. That means `novaterm` or
`novacom` from the webOS SDK (the Palm Novacom driver). The TouchPad must be plugged in by USB.

**Easiest:** save the capture below on your computer as `capture.sh`, then run:

```sh
novacom run file:///bin/sh < capture.sh
```

**Or** open `novaterm` and paste the whole block in.

Either way it prints where it saved the report:

- **`/media/internal/audio-report-<date>.txt`:** enter USB drive mode on the TouchPad and copy
  the file from the TouchPad's drive.
- **`/var/log/audio-report-<date>.txt`:** this happens when the TouchPad is already in USB
  drive mode. Copy it to your computer with:

  ```sh
  novacom get file:///var/log/audio-report-<date>.txt > audio-report.txt
  ```

The capture only reads. It changes nothing on the TouchPad apart from writing the report file
(about 130 KB).

```sh
N=audio-report-$(date +%Y%m%d-%H%M%S).txt
F=/media/internal/$N
touch "$F" 2>/dev/null || F=/var/log/$N
{
echo "== when"; date; cat /proc/uptime
echo "== kernel"; cat /proc/version
echo "== build"; cat /etc/palm-build-info
echo "== package log"; cat /var/log/org.webosarchive.kernels.uberkernel-tpce-audiotest.log 2>&1
echo "== playback / capture"
for p in /proc/asound/card0/pcm0p/sub0 /proc/asound/card0/pcm0c/sub0; do echo "-- $p"; cat $p/status $p/hw_params 2>&1; done
echo "== clocks"
for c in /sys/kernel/debug/clk/codec_i2s_*; do echo "$(basename $c) enable=$(cat $c/enable 2>&1) rate=$(cat $c/measure 2>&1)"; done
echo "== codec registers"; cat /sys/kernel/debug/asoc/WM8994.wm8994-codec/codec_reg
echo "== mixer"; amixer contents 2>&1
echo "== kernel log"; dmesg
echo "== system log (audio, power, bluetooth)"
grep -h -i -E "audiod|pulse|powerd_suspend|bluetooth|a2dp|mediaserver|wm8994|msm_device_put|FLL" /var/log/messages* 2>/dev/null | tail -n 3000
} > "$F" 2>&1
sync
echo "Saved $F ($(wc -c < "$F") bytes)"
```

### What it collects, and why

| Section | Why |
|---|---|
| when, kernel, build | Confirms the test kernel was running: the kernel line must contain `wm8994fll`. Also gives the uptime and the webOS CE build. |
| package log | When the test kernel was installed or removed. |
| playback / capture | Whether sound was actually playing, and at what rate. |
| clocks | The audio clocks the codec locks to. They should read about 1.536 MHz and 12.288 MHz. |
| codec registers | The audio chip's settings: clock source and lock (0x200, 0x220–0x224), EQ, and routing. |
| mixer | The full routing and volume state. |
| kernel log | The most important part. It shows every time the speaker was switched on or off, every sleep and wake, and every time the fix re-locked the clock (`unconfigure_wm_hw: FLL1 stopped`). If `aif1 codec rates are already configured` shows up after a wake, the fix missed a path. |
| system log | What audiod, PulseAudio, sleep and Bluetooth were doing around the time it happened. |

## Optional: the relock test

This shows whether the grain is still the audio clock (which the fix is meant to prevent) or
something else. Run it **while the grainy sound is playing**, after the first capture:

```sh
R=/sys/kernel/debug/asoc/WM8994.wm8994-codec/codec_reg
echo "200 10" > $R; echo "220 0" > $R; echo "220 1" > $R; echo "200 11" > $R
```

It switches the audio chip's clock off and straight back on, so it locks again. You may hear a
tiny gap. Then tell us **whether the grain stopped at once**, and run the capture again.

- **Grain stopped:** the clock still mislocked on some path, and the second capture helps find
  which.
- **Grain stayed:** this is a different fault. That's just as useful to know.

## Going back

Remove **UberKernel (TouchPad CE) Audio Test** in Preware and restart when asked. Your TouchPad
goes back to webOS CE's normal kernel.
