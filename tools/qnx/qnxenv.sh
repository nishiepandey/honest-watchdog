# Source this (bash) to use your QNX SDP 8.0 install:
#   QNX_SDP=~/qnx800 source tools/qnx/qnxenv.sh
_sdp="${QNX_SDP:-$HOME/qnx800}"
[ -f "$_sdp/qnxsdp-env.sh" ] || { echo "QNX SDP 8.0 not found at $_sdp (set QNX_SDP)"; return 1; }
source "$_sdp/qnxsdp-env.sh" >/dev/null
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 MAKEFLAGS="$MAKEFLAGS -j1"
echo "QNX env: QNX_HOST=$QNX_HOST"
