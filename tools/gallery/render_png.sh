#!/usr/bin/env bash
# Render an SVG/HTML file to PNG with headless Chromium (snap: writes under $HOME only).
# Usage: tools/gallery/render_png.sh <in.svg|in.html> <out.png> [W] [H]
set -euo pipefail
in="$(realpath "$1")"; out="$2"; w="${3:-1600}"; h="${4:-900}"
tmp="$HOME/render_png_$$.png"
timeout 90 nice -n 10 chromium --headless --disable-gpu --no-sandbox --hide-scrollbars \
  --window-size="$w,$h" --screenshot="$tmp" "file://$in" >/dev/null 2>&1
mv "$tmp" "$out"
echo "$out"
