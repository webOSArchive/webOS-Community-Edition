# es-lower, prebuilt

The rootfs part of es-lower at device paths: the output of `package/make-seed.sh`.
`build/full-ce/bake.py` (tier "es-lower") copies it into the image and adds the shim
to BrowserServer's `LD_PRELOAD`, so the bake stays offline. Rebuild the pieces
(`lower/build.sh`, `csslower/build.sh`, `shim/build.sh`, `polyfill/`), run
`package/make-seed.sh packages/es-lower/prebuilt`, put this README back, and commit
both together.

- `usr/lib/eslshim.so`: the `LD_PRELOAD` shim (script and stylesheet hooks).
- `usr/palm/eslower/seed/`: the helpers xz-compressed for the device's minimal
  decoder, their MD5SUMS, and VERSION (a content hash).
- `usr/palm/eslower/seed.sh` and `etc/event.d/ce-eslower-seed`: every boot, unpack
  the seed into `/media/cryptofs/eslower` unless the copy there is current.
