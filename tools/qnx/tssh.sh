#!/usr/bin/env bash
# ssh/scp to the QEMU QNX target via the user-mode port forward (localhost:11022).
# QNX sshd waits for backgrounded children: use one detached local ssh per background job.
O=(-o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -o ConnectTimeout=5)
case "${1:-}" in
  scp) shift; exec scp -P 11022 "${O[@]}" "$@" ;;
  *) exec ssh -p 11022 "${O[@]}" root@127.0.0.1 "$@" ;;
esac
