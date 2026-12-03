#!/usr/bin/env bash
# Put your own robot picture on the dashboard: install-avatar.sh /path/to/picture.gif
# Copied to data/avatar/robot.<ext> (gitignored, never committed). Without one the dashboard shows Dotty's icon.
set -euo pipefail
src="${1:?usage: install-avatar.sh PICTURE (.gif .png .jpg .webp)}"
ext="${src##*.}"; ext="${ext,,}"
case "$ext" in gif|png|jpg|webp) ;; *) echo "use a .gif, .png, .jpg or .webp file" >&2; exit 1;; esac
[[ -f "$src" ]] || { echo "$src not found" >&2; exit 1; }
dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/data/avatar"
mkdir -p "$dir"; rm -f "$dir"/robot.*
install -m 644 "$src" "$dir/robot.$ext"
echo "avatar installed: $dir/robot.$ext"
