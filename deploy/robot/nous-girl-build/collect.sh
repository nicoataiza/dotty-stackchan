#!/usr/bin/env bash
# AI-drafted (Claude Sonnet 5.5); human review pending.
# Copy the five images of a finished build in idf's layout and write SHA256SUMS (the file flash_firmware.py checks).
#
# usage: collect.sh <work dir given to build.sh> <out dir>      (out dir must be new or empty)
set -euo pipefail
[[ $# -eq 2 ]] || { sed -n '2,6p' "${BASH_SOURCE[0]}" >&2; exit 2; }
src="$1/fw/build"; out="$2"
[[ -f "$src/xiaozhi.bin" ]] || { echo "$src/xiaozhi.bin not found: run build.sh first" >&2; exit 1; }
if [[ -d "$out" && -n "$(ls -A "$out")" ]]; then echo "$out is not empty; a recorded image set is never overwritten" >&2; exit 1; fi
mkdir -p "$out/bootloader" "$out/partition_table"
cp "$src/bootloader/bootloader.bin" "$out/bootloader/"
cp "$src/partition_table/partition-table.bin" "$out/partition_table/"
cp "$src/ota_data_initial.bin" "$src/xiaozhi.bin" "$src/generated_assets.bin" "$out/"
cp "$src/flash_args" "$out/flash_args.txt"
( cd "$out" && sha256sum bootloader/bootloader.bin partition_table/partition-table.bin ota_data_initial.bin xiaozhi.bin generated_assets.bin > SHA256SUMS )
cat "$out/SHA256SUMS"
