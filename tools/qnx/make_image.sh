#!/usr/bin/env bash
# Build the QEMU x86_64 QNX 8.0 image with mkqnximage (outside the repo:
# images are never committed). Heavy job: hold ops/lock.py + thermal logger.
# Usage: tools/qnx/make_image.sh [vm_dir]
set -euo pipefail
repo="$(cd "$(dirname "$0")/../.." && pwd)"
vm="${1:-$HOME/qnxvm/honest-watchdog}"
source "$repo/tools/qnx/qnxenv.sh"
mkdir -p "$vm/local/snippets"
cp "$repo/target/image/post_start.custom" "$vm/local/snippets/post_start.custom"
cd "$vm"
run_id="image-$(date -u +%Y%m%dT%H%M%SZ)"
out="$repo/evidence/target/$run_id"; mkdir -p "$out"
{ echo "host: $(uname -srm)"; echo "QNX_HOST=$QNX_HOST"; echo "QNX_TARGET=$QNX_TARGET"; qcc -V 2>&1 | head -20; } > "$out/toolchain.txt" 2>&1 || true
nice -n 10 mkqnximage --type=qemu --arch=x86_64 --cpu=1 --ram=1G \
  --ssh-ident="${SSH_IDENT:-$HOME/.ssh/id_rsa.pub}" --noprompt 2>&1 | tee "$out/mkqnximage.txt"
grep -q autostart "$vm/local/snippets/post_start.custom" || { echo "post_start snippet was overwritten"; exit 3; }
cp output/build/startup.sh "$out/" 2>/dev/null || true
grep -rn "autostart" output/build/ > "$out/snippet-check.txt" 2>&1 || echo "WARNING: autostart hook not found in build files" | tee -a "$out/snippet-check.txt"
ls -la output/ > "$out/output-ls.txt"
echo "image built: $vm (evidence ${out#$repo/})"
