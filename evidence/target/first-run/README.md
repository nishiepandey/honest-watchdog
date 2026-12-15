# First target run — QNX 8.0 on QEMU x86_64 (KVM, 1 vCPU), emulated Intel 6300ESB

Host clock: 2026-12-15 ~14:26–14:32 UTC. Build: evidence/target/build-1 (qcc 12.2.0 gcc_ntox86_64, 0 warnings).

1. `target-identity.txt` — uname, pidin info, pci-tool line for 8086:25ab "6300ESB Watchdog Timer".
2. `wdtop-first.txt` — stack running, three tasks HEALTHY, hardware ARMED, timeout 2998 ms.
3. **Defect found on target (fixed):** with the lock register written via `pci_device_cfg_wr8()` the read-back showed 0x03 but the watchdog never fired (no QEMU WATCHDOG event 40 s after the supervisor was killed). QEMU's model latches the lock register only on a 1-byte config write (and 0x60 only on a 2-byte one); the read-back came from generic config storage. wdtd now writes these two registers with explicit width CF8/CFC configuration cycles.
4. After the fix (`killsup-qmp-events.txt`, `killsup-console.txt`): `hwfault killsup` at target t=23.736 s → wdtd "owner closed ... reset in <= 2998 ms" → QEMU QMP `WATCHDOG {"action":"reset"}` 4.06 s after the host started listening (≈3 s after the kill) → `RESET` → reboot → wdtd "boot cause WATCHDOG" → honestwd "BOOT previous reset: WATCHDOG: no last words (supervisor could not run)" → re-armed.
5. `console-all-first-session.txt` — every honestwd/wdtd console line of the first session (qemu.out line numbers): hang/spin/crash restarts, crash-loop escalation with last words 'ctrl: 3 restarts in 60s, still dying', runaway reset, boots. 6. pidin while idle: honestwd 20f, wdtd 50f (receiving threads run at the priority of the last message).
