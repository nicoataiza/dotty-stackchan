#!/usr/bin/env bash
# Download NVIDIA Parakeet TDT 0.6B v2 (English, CC-BY-4.0), sherpa-onnx int8 export, into $MODELS_DIR/parakeet, checked
# by sha256. Used by ASR_MODE=shadow|parakeet (config.template.yaml). ~480 MB download, ~660 MB on disk.
# AI-drafted (Claude Opus 5.5); human review pending.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
models="${MODELS_DIR:-$(grep -E '^MODELS_DIR=' "$here/.env" 2>/dev/null | cut -d= -f2-)}"
[[ -n "$models" && "$models" != "<MODELS_DIR>" ]] || { echo "set MODELS_DIR (in .env or the environment)" >&2; exit 1; }
url="https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8.tar.bz2"
sha="6fc4426b54aa549a0019b8a75b8dea59164e71790a37ac56a045ad57f915f714"
dest="$models/parakeet"
if [[ -f "$dest/encoder.int8.onnx" && -f "$dest/tokens.txt" ]]; then echo "already in $dest"; exit 0; fi
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
curl -fSL --retry 3 -o "$tmp/m.tar.bz2" "$url"
echo "$sha  $tmp/m.tar.bz2" | sha256sum -c --quiet
tar -xjf "$tmp/m.tar.bz2" -C "$tmp"
mkdir -p "$dest"
cp "$tmp"/sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8/{encoder,decoder,joiner}.int8.onnx \
   "$tmp"/sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8/tokens.txt "$dest/"
echo "Parakeet in $dest; set ASR_MODE=shadow (or parakeet) in .env, then: python3 render_config.py && docker compose up -d xiaozhi"
