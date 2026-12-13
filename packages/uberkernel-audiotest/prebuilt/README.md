# Patched UberKernel, prebuilt for the image

The kernel from the audio test package (`scripts/uberkernel-audiotest.sh`, VERSION 1.0.0):
UberKernel 3.0.5-93 plus the WM8994 FLL relock (`../kernel/0001-*.patch`). Its `uImage` md5 is
`07cf43b36b9d38c6d23d30bac4f2ab9f`; `System.map` comes from the same build.

`build/full-ce/bake.py` (tier UberKernel) lays down the UberKernel ipk's boot files and modules,
then replaces `uImage` and `System.map` with these. The audio drivers are built in and
`CONFIG_MODVERSIONS` is off, so the shipped modules and `config` stay as they are. Rebuild with
the script and copy both files here together.
