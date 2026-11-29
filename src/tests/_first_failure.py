"""Record the first failing test of a session for the mutation runner (Refs #3121).

``scripts/dev/run_mutmut.py`` sets ``MUTMUT_FIRST_FAILURE_FILE`` to a path in the
private scratch directory of one check and reads it after pytest has exited, so
the verdict line names the test that decided the verdict. Without the variable
the plugin does nothing. The name is duplicated in the runner because this
module runs in the ``mutants/`` tree and must not import from ``scripts/``
(Refs #1600).
"""

import json
import os

FIRST_FAILURE_ENV = "MUTMUT_FIRST_FAILURE_FILE"


def record_first_failure(nodeid: str, when: str) -> None:
    """Write ``nodeid`` and its phase unless an earlier failure is already recorded."""
    target = os.environ.get(FIRST_FAILURE_ENV, "").strip()
    if not target:
        return
    try:
        descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except OSError:
        # Already recorded (``FileExistsError``) or not writable: the verdict must not depend on it.
        return
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump({"nodeid": nodeid, "when": when}, handle)


def pytest_runtest_logreport(report):
    if report.failed:
        record_first_failure(report.nodeid, report.when)


def pytest_collectreport(report):
    if report.failed:
        record_first_failure(report.nodeid, "collect")
