"""pytest plugin: note the last started test of each process and the durations so far (Refs #3121).

Loaded by test_slices.py with ``-p``; slice_watch.py reads the files. Without UNIT_SLICE_PROGRESS it does nothing.
It writes test names, process IDs, seconds and, on SIGUSR1, stacks (file, line and function, no values).
Whatever fails in here is dropped: a note about a test must never decide its result.
"""

import contextlib
import faulthandler
import os
import signal
from pathlib import Path

VARIABLE = "UNIT_SLICE_PROGRESS"


def _write(path: Path, text: str, mode: str = "w") -> None:
    with path.open(mode, encoding="utf-8", errors="replace") as handle:
        handle.write(text)


class Progress:
    def __init__(self, folder: Path, name: str, notes_tests: bool, reports: bool) -> None:
        self.folder, self.name = folder, name
        self.notes_tests, self.reports = notes_tests, reports
        with contextlib.suppress(Exception):
            # The C handler of faulthandler writes at once, also while a test waits in C code that keeps the GIL.
            stack = os.open(folder / f"stack-{name}.txt", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
            faulthandler.register(signal.SIGUSR1, file=stack, all_threads=True, chain=False)
        self.note("" if notes_tests else "(distributes the tests)")

    def note(self, test: str) -> None:
        with contextlib.suppress(Exception):
            _write(self.folder / f"last-{self.name}.txt", f"{os.getpid()}\n{test}\n")

    def pytest_runtest_logstart(self, nodeid: str) -> None:
        if self.notes_tests:
            self.note(nodeid)

    def pytest_runtest_logreport(self, report) -> None:
        if self.reports:
            with contextlib.suppress(Exception):
                # The format of --durations, which pytest prints only after the last test.
                line = f"{report.duration:.2f}s {report.when:<8} {report.nodeid}\n"
                _write(self.folder / "durations.txt", line, "a")


def pytest_configure(config) -> None:
    folder = os.environ.get(VARIABLE)
    if not folder:
        return
    with contextlib.suppress(Exception):
        worker = getattr(config, "workerinput", {}).get("workerid")
        # The main process of xdist runs no test itself, but it receives every report.
        distributes = worker is None and bool(getattr(config.option, "tx", None))
        progress = Progress(Path(folder), worker or "main", not distributes, worker is None)
        config.pluginmanager.register(progress, "unit-slice-progress")
