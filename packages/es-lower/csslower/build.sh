#!/bin/sh
# Builds csslower for the TouchPad (static armv7 musl, hard-float: a static binary
# brings its own libc, so the device's glibc 2.8 and softfp ABI don't matter) and,
# with --host, for this machine too (fast iteration and tests).
# The cargo registry lives in the docker volume eslower-cargo between builds.
set -e
HERE=$(cd "$(dirname "$0")" && pwd)
IMG=messense/rust-musl-cross:armv7-musleabihf
CMD="cargo build --release"
[ "$1" = "--host" ] && CMD="$CMD --target x86_64-unknown-linux-gnu && $CMD"
docker run --rm -v eslower-cargo:/root/.cargo/registry -v "$HERE":/src -w /src $IMG \
    sh -c "$CMD && chown -R $(id -u):$(id -g) /src/target /src/Cargo.lock"
ls -la "$HERE/target/armv7-unknown-linux-musleabihf/release/csslower"
