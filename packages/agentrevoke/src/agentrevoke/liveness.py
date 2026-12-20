"""Is the process that was running a run still alive? (Spec §12: a run is never
left "indefinitely active".)

Each run records, in its `run.started` event, the process id (pid), that
process's start time and the computer's name. A run still marked "running" is
treated as abandoned only when all of these hold:

- it was started on this computer (another computer's processes can't be checked);
- no process with that pid exists, or one exists but started at a different
  time (the system reused the number for an unrelated program).

Anything uncertain counts as alive, so a run that is genuinely working (for
example one of several studies running side by side) is never cancelled.
"""

from __future__ import annotations

import os
import socket
from pathlib import Path


def process_start(pid: int) -> str | None:
    """The process's start time in clock ticks since boot (Linux /proc field 22),
    or None where /proc is not available."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return None
    # The command name (field 2) is in parentheses and may contain spaces.
    fields = stat[stat.rindex(")") + 2:].split()
    return fields[19] if len(fields) > 19 else None


def this_process() -> dict[str, object]:
    pid = os.getpid()
    return {"pid": pid, "start": process_start(pid), "host": socket.gethostname()}


def is_alive(info: dict | None) -> bool:
    """True unless we can be sure the recorded process has gone."""
    if not isinstance(info, dict) or not isinstance(info.get("pid"), int):
        return True  # nothing recorded: cannot tell, so leave it alone
    if info.get("host") != socket.gethostname():
        return True
    pid = info["pid"]
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass  # exists, owned by someone else
    except OSError:
        return True
    recorded, now = info.get("start"), process_start(pid)
    if recorded is not None and now is not None and recorded != now:
        return False  # the pid now belongs to a different process
    return True
