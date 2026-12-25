"""Write a line about a running unit slice every few seconds, and its stacks before the step limit (Refs #3121).

A job that GitHub ends at its limit may lose its whole log. The lines name time, available memory and the last
started test of each pytest process; they go to the visible log and to the file that is uploaded.

The thread only reads and sends SIGUSR1 to processes that handle it. It neither waits for nor ends the slice, and
an error in here ends the thread, not the slice.
"""

import contextlib
import os
import re
import signal
import threading
import time
from collections.abc import Callable
from pathlib import Path

LONGEST_NAME = 160
# Time for the processes to write their stacks.
STACK_SECONDS = 2


def _stamp() -> str:
    return f"[slice {time.strftime('%H:%M:%SZ', time.gmtime())}]"


def available_memory() -> str:
    """MemAvailable of the machine; empty where /proc does not exist."""
    with contextlib.suppress(OSError):
        if match := re.search(r"^MemAvailable:\s+(\d+) kB", Path("/proc/meminfo").read_text(), re.MULTILINE):
            return f"{int(match[1]) // 1024} MB available"
    return "memory unknown"


def processes(progress: Path) -> list[tuple[str, int, str, float]]:
    """Name, process ID, last started test and seconds since then of each pytest process."""
    found = []
    for path in sorted(progress.glob("last-*.txt")):
        with contextlib.suppress(OSError, ValueError):
            pid, _, test = path.read_text(encoding="utf-8").partition("\n")
            age = max(0.0, time.time() - path.stat().st_mtime)
            found.append((path.stem.removeprefix("last-"), int(pid), test.strip(), age))
    return found


def status(progress: Path) -> str:
    parts = [available_memory()]
    for name, pid, test, age in processes(progress):
        gone = Path("/proc/self").exists() and not Path(f"/proc/{pid}").exists()
        state = "ended, last " if gone else ""
        if test.startswith("("):
            parts.append(f"{name} {state}{test}")
        else:
            parts.append(f"{name} {age:.0f}s {state}{test[:LONGEST_NAME] or 'no test started'}")
    return f"{_stamp()} {' | '.join(parts)}"


def request_stack(pid: int) -> bool:
    """Send SIGUSR1 if the process handles it; unhandled, the signal would end the process."""
    try:
        text = Path(f"/proc/{pid}/status").read_text()
        handled = int(re.search(r"^SigCgt:\s+([0-9a-f]+)", text, re.MULTILINE)[1], 16)
        if not handled >> (signal.SIGUSR1 - 1) & 1:
            return False
        os.kill(pid, signal.SIGUSR1)
    except (OSError, TypeError):
        return False
    return True


def stacks(progress: Path) -> str:
    asked = [(name, request_stack(pid)) for name, pid, _, _ in processes(progress)]
    time.sleep(STACK_SECONDS)
    parts = []
    for name, sent in asked:
        text = ""
        with contextlib.suppress(OSError):
            text = (progress / f"stack-{name}.txt").read_text(encoding="utf-8", errors="replace").rstrip()
        parts.append(f"{_stamp()} stacks of {name}\n{text or ('none written' if sent else 'not available')}")
    return "\n".join(parts) or f"{_stamp()} stacks: no process known"


def watch(progress: Path, emit: Callable[[str], None], interval: float, stacks_at: float | None) -> None:
    """Emit a line per interval and, once, the stacks at the given time.monotonic()."""
    while True:
        due = stacks_at is not None and stacks_at - time.monotonic() <= interval
        time.sleep(max(0.0, stacks_at - time.monotonic()) if due else interval)
        emit(status(progress))
        if due:
            stacks_at = None
            emit(stacks(progress))


def start(progress: Path, emit: Callable[[str], None], interval: float, stacks_at: float | None) -> None:
    def guarded() -> None:
        try:
            watch(progress, emit, interval, stacks_at)
        except Exception as error:
            with contextlib.suppress(Exception):
                emit(f"{_stamp()} the watcher stopped ({type(error).__name__}); the tests go on")

    # A daemon thread: the slice ends without waiting for it.
    threading.Thread(target=guarded, name="slice-watch", daemon=True).start()
