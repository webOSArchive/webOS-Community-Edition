# UberKernel (TouchPad CE) Audio Test (feed ipk)

`org.webosarchive.kernels.uberkernel-tpce-audiotest` is a test kernel for the grainy-audio bug:
all sound on the TouchPad suddenly turns grainy and distorted, system-wide, until audiod
restarts (the "PulseAudio Restarter" workaround). The bug has been around for over 15 years.

Plan: testers on Preware first. If it holds up, it goes into an OTA.

Build: `scripts/uberkernel-audiotest.sh` →
`build/work/ipk/org.webosarchive.kernels.uberkernel-tpce-audiotest_<VERSION>_armv7.ipk`.
It needs the PDK's gcc 4.3.3 in `/opt/PalmPDK/arm-gcc`.

## Root cause

A community member found the root cause (report of 2026-12-08, "HP TouchPad grainy audio:
root cause and proposed fix for webOS CE"). We checked it against the UberKernel source and on
a TouchPad.

- The WM8994 codec's playback clock comes from its FLL1, which multiplies the I2S bit clock
  (BCLK, 1.536 MHz) that the MSM8660 drives into it.
- `snddev_icodec` stops BCLK whenever a sound device (speaker, headset) closes.
- `configure_wm_hw()` in `sound/soc/msm/msm8x60.c` locked FLL1 once per boot, then returned
  early on every later open ("aif1 codec rates are already configured"). FLL1 stayed enabled
  through every BCLK gap.
- Every now and then it came back mislocked. The DAC was then clocked wrong while the PCM data
  stayed clean, and the codec registers looked the same as healthy.
- Evidence: during a live glitch, toggling FLL1 alone (through the codec's debugfs registers)
  cleared it at once.

Checked here:
- The only `dev_ops.close` caller on 8x60 is `msm_device_put()`, and BCLK is only switched in
  `snddev_icodec` open/close, so every BCLK gap goes through the patched function.
- **Sleep/wake is the main trigger, and the report missed it.** audiod closes the speaker before
  every suspend. The TouchPad suspends and wakes every few seconds while "asleep". The codec's
  LDOs are powered down in suspend, and on every wake:
  - `wm8994_resume` restored all registers from cache (FLL1_ENA=1);
  - Palm's `msm_soc_card_resume_post()` called `configure_wm_hw()`;
  - both happened before the snddev reopened and BCLK started.
  So on every wake the FLL was enabled first and its reference appeared under it afterwards.
- Headphone plug/unplug does **not** close the snddev: routing changes inside the codec, on the
  same BCLK and FLL. Bluetooth A2DP doesn't use the codec at all.

## The fix

`kernel/0001-wm8994-relock-fll-on-snddev-open.patch` changes `sound/soc/msm/msm8x60.c`:

- Before a primary-I2S device closes, the FLL is stopped through the codec driver
  (`snd_soc_dai_set_pll(dai, fll, 0, 0, 0)`) and the cached rate is cleared. The next open
  then programs the FLL from scratch, after BCLK is running again.
- The community report counted open devices per direction. This patch doesn't:
  `snddev_icodec` allows one open device per direction (`-EBUSY` otherwise).
- On wake, `msm_soc_card_resume_post()` no longer locks the FLLs before the reopen:
  - it reopens the snddevs first, so `msm_device_put()` locks them after BCLK starts;
  - a snddev that is still open is locked again (BCLK is running);
  - the stock calls also passed an uninitialised `copp_id`.
- If the close fails, the FLL is locked again at once. A failed FLL setup no longer leaves a
  stale cached rate.
- The kernel shows up in `/proc/version` as `(v3.0.5-93-wm8994fll@org.webosarchive.kernels)`.

`kernel/0000-build-timeconst-modern-perl.patch` is a build fix only (`defined(@array)`).

Built from tag `uber-3.0.5-93` of github.com/rwhitby/webos-uber-kernel, with the shipped
kernel's own config.
- The script refuses to build if the config drifts.
- Unpatched, this build gives the same global symbols and modules as the shipped kernel.
- The PDK's compiler doesn't know `-mtune=cortex-a9`, so the tune is cortex-a8 (instruction
  scheduling only).
- The audio drivers are built in and `CONFIG_MODVERSIONS` is off, so only `uImage` changes.
  The shipped modules still load.
- GPL: the package carries both patches. The base source is the public tag.

## What it installs

- **postinst:** replaces `/boot/uImage-2.6.35-palm-tenderloin`, and only if it is exactly CE's
  UberKernel 3.0.5-93 (md5 `f120c02c…`, the file `bake.py` ships), or already this kernel.
  - It refuses on anything else, on a non-TouchPad, or when `/boot/uImage` is repointed (an
    OTA pending).
  - The original is backed up to `/var/palm/<package id>/` and checked first.
  - The new kernel is copied next to the target, checked, then renamed into place.
- **prerm:** puts the backup back, but only if `/boot` still holds this package's kernel. If an
  OTA or a Doctor replaced the kernel since, it leaves it alone. It never leaves the device
  without a verified kernel.
- Log: `/var/log/org.webosarchive.kernels.uberkernel-tpce-audiotest.log`.
- Preware asks for a restart after install, update and removal.

## Checked (2026-12-08, test TouchPad d3a223af, CE 3.2.0 / 600121)

- RAM-booted first (`novacom boot mem://`), then installed through ipkgservice's own commands
  (`ipkg -o /media/cryptofs/apps install`, then the postinst) and booted from flash.
- At audiod startup the log shows `unconfigure_wm_hw: FLL1 stopped` / `FLL2 stopped` and a full
  re-setup. "already configured" no longer appears.
- 30 forced speaker close/open cycles (`amixer cset numid=15 0/1`): 31 stops (one from audiod's
  startup), no errors.
- Registers afterwards: 0x220=1, 0x221=0x700, 0x223=0x800, 0x224=0xc83. Clocks 1.535916 MHz and
  12.288027 MHz, the same as a healthy stock device.
- Removal restored `f120c02c…` exactly and deleted the backup. Reinstall worked, and a second
  postinst run does nothing.
- Listening tests 1–7 (below), by ear:
  - speaker, headphones switched mid-song, sounds mixed over music, 8 min of video with good
    lip sync, mic recording played back, three 5+ min sleeps (on build #3, after the resume
    fix): all good;
  - Bluetooth: silent on the first connect, fine on the second. The snddev and codec were
    untouched during both, and the logs point at the Bluetooth stack (iPhone-style HFP
    commands), so not this kernel.
- Build #2 had no resume fix: every wake logged "already configured", because resume_post had
  locked the FLL before BCLK started. Build #3, 3 sleeps: 32 wakes, 31 FLL stops, 0 "already
  configured", 0 errors. Each wake reopens the snddev, then locks the FLL.
- Update path checked: the old prerm restores UberKernel, then the new postinst installs.

## Test plan

### On the CE test device, before testers

1. **Speaker:** play music. Clean sound, no new clicks at start or stop.
2. **Headphones:** plug in and unplug mid-song, a few times. Sound moves both ways with no grain.
3. **Bluetooth A2DP:** connect a headset, play, disconnect. Sound comes back to the speaker.
4. **Notification over music:** send an email or message, change the volume, press keys.
5. **Video:** play a video for several minutes. Lip sync stays right (the DAC clock drives it).
6. **Microphone** (FLL2 changed too): record a voice memo or video and play it back. Try a call
   app if one is installed.
7. **Sleep and wake** (unplug USB first: USB blocks suspend): screen off 5+ minutes, wake, play.
   Repeat 5+ times.
8. **Luna Restart and Reboot** from the power menu: audio is back after each.
9. **Removal:** remove in Preware, restart, `/proc/version` shows the plain UberKernel build
   string, audio works. Reinstall.

### Testers (Preware)

- **Who:** HP TouchPad (Wi-Fi or 4G) on webOS CE 3.1.0 or 3.2.0. Other devices are refused,
  and nothing is changed on them.
- **Install:** Preware → the package → Install → Restart when asked.
  - Check (optional, novaterm or SSH): `cat /proc/version` contains `wm8994fll`.
- **Use the TouchPad normally for at least two weeks.** Use the speaker, headphones and
  Bluetooth, and let it sleep. Before this kernel, the grain showed up anywhere from shortly
  after a boot to about a day of uptime.
- **Report weekly, even when nothing happens:**
  - days on the kernel;
  - whether the grain appeared;
  - any new audio problem: no sound, clicks, a delay before sound starts, the mic not working,
    Bluetooth problems.
- **If the grain does appear,** follow [Docs/audio-fix-reporting.md](../../Docs/audio-fix-reporting.md) (what to capture, and how). In short, before restarting audio:

  ```sh
  cat /proc/version /proc/uptime
  dmesg | grep -E "msm_device_put|unconfigure_wm_hw|already configured|FLL|Could not configure"
  grep -E "^ *(200|220|221|223|224|240):" /sys/kernel/debug/asoc/WM8994.wm8994-codec/codec_reg
  cat /var/log/org.webosarchive.kernels.uberkernel-tpce-audiotest.log
  ```

  Then note what you were doing and send it. Restarting audio with PulseAudio Restarter
  still works as before.
- **To go back:** remove the package in Preware and restart.

### Before it goes into an OTA

- The tester period ends with no grain on any device, and no new audio problems.
- Decide how the OTA carries it: the kernel file in `/boot` directly, the way `bake.py` bakes
  UberKernel. The OTA has never shipped a kernel, so rehearse it on a test device first.
- **Testers who remove the package after the OTA.** The prerm restores its backup whenever
  `/boot` holds a kernel with this package's md5. If the OTA ships a byte-identical kernel, a
  later removal would put the old UberKernel back over the OTA's kernel. So the OTA must do one
  of these:
  - delete `/var/palm/org.webosarchive.kernels.uberkernel-tpce-audiotest/`, so the prerm finds
    no backup and keeps the kernel (preferred: one line, and the build can be reused);
  - or ship a separate build with a different md5.
- If the OTA's kernel differs from this one, the prerm sees a kernel that isn't its own and
  leaves it alone.
- A stock webOS 3.0.5 TouchPad running WebOS Internals' UberKernel 3.0.5-93 has the same
  kernel file CE bakes, so the postinst would accept it. The feed's webOS-version minimum keeps
  Preware from offering the package there; only a WOSQI or `ipkg` install reaches that case.
  The kernel base is the same, so it would work there.
