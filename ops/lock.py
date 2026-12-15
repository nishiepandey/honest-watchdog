"""Exclusive builder lock. Usage: python3 ops/lock.py acquire|status|release [owner] [pid]

The lock records the builder's PID plus its kernel start time so a recycled PID
is never mistaken for the original owner. A lock is stale only when that exact
process is verifiably gone.
"""
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

LOCK = Path(__file__).with_name("builder.lock")


def start_ticks(pid: int):
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]
    except OSError:
        return None


def alive(info: dict) -> bool:
    return start_ticks(int(info["pid"])) == info["start_ticks"]


def main() -> int:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    info = json.loads(LOCK.read_text()) if LOCK.exists() else None
    if cmd == "status":
        if not info:
            print("FREE")
        else:
            print(("HELD" if alive(info) else "STALE"), json.dumps(info))
        return 0
    if cmd == "acquire":
        owner, pid = sys.argv[2], int(sys.argv[3])
        if info and alive(info) and int(info["pid"]) != pid:
            print("BUSY", json.dumps(info))
            return 1
        new = {"owner": owner, "pid": pid, "start_ticks": start_ticks(pid),
               "acquired_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
               "replaced": info if info and not alive(info) else None}
        tmp = LOCK.with_suffix(".tmp")
        tmp.write_text(json.dumps(new, indent=1))
        os.replace(tmp, LOCK)
        print("ACQUIRED", json.dumps(new))
        return 0
    if cmd == "release":
        if info and int(info["pid"]) == int(sys.argv[3]):
            LOCK.unlink()
            print("RELEASED")
            return 0
        print("NOT_OWNER")
        return 1
    print("unknown command")
    return 2


if __name__ == "__main__":
    sys.exit(main())
