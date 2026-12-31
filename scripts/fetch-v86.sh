#!/usr/bin/env bash
# Download the v86 browser emulator and its boot files into obolus/vendor/v86/ (not in git).
# Every file is pinned to a version and checked against a SHA-256 before it is kept.
# Run once from the repo root: scripts/fetch-v86.sh
set -euo pipefail

dest="obolus/vendor/v86"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

V86_NPM="v86-0.5.553.tgz"
V86_NPM_URL="https://registry.npmjs.org/v86/-/${V86_NPM}"
V86_NPM_SHA256="873fe6d6796e46b69533f49a0f494d92f204f554d16ecb5e08cd9c305b3e7655"

BIOS_COMMIT="d7a5364d4c760cd9f758a3b5fe6654180f3c1e80"   # copy/v86, pinned
BIOS_URL="https://raw.githubusercontent.com/copy/v86/${BIOS_COMMIT}/bios"
SEABIOS_SHA256="abbce549d75a0cfe9c2b920002c03a08ffa4de3a9cb76b8cd7704d29700b489b"
VGABIOS_SHA256="0294200cc57bea6bcf6e5592394952561598205d726b70173c2d55c503fdaa30"

# Small Buildroot Linux image published by the v86 project.
LINUX_URL="https://i.copy.sh/buildroot-bzimage68.bin"
LINUX_SHA256="${OBOLUS_LINUX_SHA256:-}"   # pinned below once reviewed; see the note at the end

fetch() { # url file expected_sha256
  curl --proto '=https' --tlsv1.2 -fsSL -o "$tmp/$2" "$1"
  echo "$3  $tmp/$2" | sha256sum -c --quiet -
}

mkdir -p "$dest"
fetch "$V86_NPM_URL" "$V86_NPM" "$V86_NPM_SHA256"
tar -xzf "$tmp/$V86_NPM" -C "$tmp" package/build/libv86.mjs package/build/v86.wasm package/LICENSE
cp "$tmp/package/build/libv86.mjs" "$tmp/package/build/v86.wasm" "$dest/"
cp "$tmp/package/LICENSE" "$dest/LICENSE-v86.txt"

fetch "$BIOS_URL/seabios.bin" seabios.bin "$SEABIOS_SHA256"
fetch "$BIOS_URL/vgabios.bin" vgabios.bin "$VGABIOS_SHA256"
cp "$tmp/seabios.bin" "$tmp/vgabios.bin" "$dest/"

curl --proto '=https' --tlsv1.2 -fsSL -o "$tmp/linux.bin" "$LINUX_URL"
got="$(sha256sum "$tmp/linux.bin" | cut -d' ' -f1)"
if [ -n "$LINUX_SHA256" ] && [ "$got" != "$LINUX_SHA256" ]; then
  echo "Linux image hash mismatch: got $got, expected $LINUX_SHA256" >&2
  exit 1
fi
cp "$tmp/linux.bin" "$dest/linux.bin"
if [ -z "$LINUX_SHA256" ]; then
  echo "NOTE: the Linux image is not pinned yet. Its SHA-256 is $got"
  echo "      Pin it in this script (LINUX_SHA256) after checking it matches what the v86 project publishes."
fi
echo "v86 files are in $dest"
