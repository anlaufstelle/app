"""Test-spezifische Settings — optimiert für schnelle Test-Läufe."""

import atexit
import fcntl
import os
import shutil
import tempfile
import time
from pathlib import Path

from .dev import *  # noqa: F401, F403

# Per-Fork-Test-DB fuer den Mutationslauf (Refs #2097).
#
# mutmut forkt EIN Kind pro Mutant und laesst bis ``max_children`` davon
# gleichzeitig laufen. Bis #2097 liefen alle diese pytest-Prozesse gegen
# dieselbe Test-DB (``addopts = "--reuse-db"``); ``transaction=True``-Tests
# committen, die Nachbarprozesse laufen in deren Zeilen und scheitern mit
# ``IntegrityError: duplicate key … (name)=(Teststelle)``. Weil mutmut die
# pytest-Exit-Codes 1 UND 3 auf ``killed`` mappt und ``-x`` die Session schon
# beim Setup-ERROR abbricht, kippt so ein Fremdfehler einen Mutanten immer nur
# von *survived* nach *killed* — der Score war strikt nach oben verzerrt.
#
# ``scripts/dev/run_mutmut.py`` vergibt je gleichzeitig laufendem Fork einen
# Slot und reicht ihn als ``MUTMUT_DB_SLOT`` durch; daraus wird hier
# ``test_<POSTGRES_DB>_mut<N>``. Der Suffix ist bewusst ``_mut`` und nicht
# ``_gw``: ``_gw<N>`` gehoert ``make test-parallel`` (pytest-xdist), und der
# Mutationslauf haelt keinen CI-Lock.
#
# Ohne die Variable (normaler ``pytest``-Lauf, ``make ci``, die in-process
# laufende Stats-Phase von mutmut) bleibt alles unveraendert — Django leitet
# den Namen dann wie bisher als ``test_<POSTGRES_DB>`` ab.
#
# Die Formel ist bewusst dupliziert (Gegenstueck:
# ``run_mutmut.py::slot_test_db_name``): dieses Modul laeuft im
# ``mutants/``-Tree und darf nichts aus ``scripts/`` importieren — ein
# Import-Fehler dort bricht das Test-Listing und der Lauf zaehlt null
# Mutanten (Refs #1600).
try:
    _mutmut_db_slot = int(os.environ.get("MUTMUT_DB_SLOT", "").strip())
except ValueError:
    _mutmut_db_slot = -1
if _mutmut_db_slot >= 0:
    DATABASES["default"] = {  # noqa: F405
        **DATABASES["default"],  # noqa: F405
        "TEST": {
            **DATABASES["default"].get("TEST", {}),  # noqa: F405
            "NAME": f"test_{DATABASES['default']['NAME']}_mut{_mutmut_db_slot}",  # noqa: F405
        },
    }

# Per-process media root (Refs #3121).
#
# ``BASE_DIR / "media"`` was shared by every pytest process: by xdist workers,
# by parallel sessions in one worktree and by every check of a mutation run
# (``mutants/src/media``). Files and the cursor of the orphan file cleanup
# (``.cleanup-orphan-storage-files-state.json``) leaked from one process into
# the next, and a cleanup test failed on unchanged production code. Each
# process that loads these settings therefore gets a fresh private directory
# and removes it when it exits.
#
# ``ANLAUFSTELLE_TEST_MEDIA_PARENT`` names the directory the process directory
# is created in. The mutation runner sets it per check and removes it after the
# check, which also covers a process that is killed before it can clean up.
# The process exports its own directory as the parent for its descendants
# (xdist workers, Django subprocesses started by tests), so their leftovers go
# away with it. Descendants get a sibling of ``media``, never a directory
# inside the media root. The name is duplicated in
# ``scripts/dev/run_mutmut.py`` because this module runs in the ``mutants/``
# tree and must not import from ``scripts/`` (Refs #1600).
_TEST_MEDIA_PARENT_ENV = "ANLAUFSTELLE_TEST_MEDIA_PARENT"

# A process killed by a signal never runs ``atexit`` and leaves its directory
# behind (Refs #3121). Each directory therefore carries the process ID in its
# name and an owner lock that the process holds for its lifetime. When a new
# directory is created, sibling directories of the same user whose lock can be
# taken are removed: a held lock means a live owner (or a forked child of it),
# and the lock works across PID namespaces, unlike a PID check. A tree is kept
# while any process directory nested in it (an xdist worker, a test
# subprocess) is alive or still being created; a directory without a lock file
# is kept as well. An empty lock file belongs to an owner between creating and
# marking it; it is kept for an hour, after that the owner died in that window.
_OWNER_LOCK_NAME = ".owner.lock"
_OWNER_LOCKS: list[int] = []
_UNMARKED_LOCK_GRACE_SECONDS = 3600


def _owner_is_alive(directory: Path) -> bool:
    """Is the owner of ``directory`` (or a forked child of it) alive, or can that not be judged?

    The owner writes its PID into the lock file only after it holds the lock.
    """
    try:
        descriptor = os.open(directory / _OWNER_LOCK_NAME, os.O_RDWR | os.O_NOFOLLOW)
    except OSError:
        return True
    try:
        if not os.read(descriptor, 32):
            return time.time() - os.fstat(descriptor).st_mtime < _UNMARKED_LOCK_GRACE_SECONDS
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return True
    finally:
        os.close(descriptor)
    return False


def _nested_process_directories(directory: Path) -> list[Path]:
    """Process directories of descendants: they are created directly inside the parent's directory."""
    try:
        return [child for child in directory.glob("anlaufstelle-test-*") if child.is_dir() and not child.is_symlink()]
    except OSError:
        return []


def _tree_has_live_owner(directory: Path) -> bool:
    """The owner or any nested process directory, at any depth, is alive or cannot be judged."""
    return _owner_is_alive(directory) or any(
        _tree_has_live_owner(child) for child in _nested_process_directories(directory)
    )


def _remove_orphaned_directories(parent: Path, own: Path) -> None:
    for candidate in parent.glob("anlaufstelle-test-*-*"):
        try:
            if candidate == own or candidate.is_symlink() or not candidate.is_dir():
                continue
            if candidate.stat().st_uid != os.getuid() or not candidate.name.split("-")[2].isdigit():
                continue
        except OSError:
            continue
        if not _tree_has_live_owner(candidate):
            shutil.rmtree(candidate, ignore_errors=True)


def _lock_owner_file(directory: Path) -> bool:
    """Lock and mark the owner file; ``False`` when the file system offers no working lock."""
    try:
        lock = os.open(directory / _OWNER_LOCK_NAME, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        return False
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        os.write(lock, str(os.getpid()).encode("ascii"))
    except OSError:
        os.close(lock)
        return False
    _OWNER_LOCKS.append(lock)  # held until the process ends
    return True


def _fresh_process_directory() -> Path:
    parent = os.environ.get(_TEST_MEDIA_PARENT_ENV, "").strip()
    base = parent if parent and os.path.isdir(parent) else tempfile.gettempdir()
    directory = Path(tempfile.mkdtemp(prefix=f"anlaufstelle-test-{os.getpid()}-", dir=base))
    # Without a working lock nobody could tell this directory from an orphan:
    # then only this process's own cleanup at exit applies, and nothing else is removed.
    if _lock_owner_file(directory):
        _remove_orphaned_directories(Path(base), directory)
    owner = os.getpid()

    def _remove() -> None:
        # A forked child inherits this handler; only the creating process removes the tree.
        # A nested directory of a descendant that outlives this process keeps the tree; the
        # next process that starts here removes it once that descendant is gone.
        if os.getpid() == owner and not any(
            _tree_has_live_owner(child) for child in _nested_process_directories(directory)
        ):
            shutil.rmtree(directory, ignore_errors=True)

    atexit.register(_remove)
    os.environ[_TEST_MEDIA_PARENT_ENV] = str(directory)
    return directory


MEDIA_ROOT = _fresh_process_directory() / "media"
MEDIA_ROOT.mkdir()

# SudoMode (Refs #683) ist in Tests deaktiviert, damit bestehende RBAC-/
# Scope-Tests ohne explizite Sudo-Session durchlaufen. Tests, die das
# Mixin-Verhalten verifizieren, leben in test_sudo_mode.py und setzen
# das Setting per Override explizit auf True.
SUDO_MODE_ENABLED = False

# Refs #1944: Der Guard fuer die ``AuditLog.detail``-Schluessel ist im Testlauf
# hart scharf (dev.py setzt ihn schon, hier ohne Env-Ausweg) — ein Schreibpunkt
# mit nicht deklariertem Schluessel soll in CI scheitern, nicht erst im Betrieb
# eine ERROR-Zeile erzeugen.
AUDIT_DETAIL_STRICT = True

# Unit-Tests erzeugen nur in den gezielten Health-Tests Backup-Artefakte.
HEALTH_BACKUP_REQUIRED = False

# Ein frischer Checkout hat bis zum ersten Upload kein ``src/media``; nur
# Produktion/Container seeden ``/data/media`` aus dem Image (Refs #2119).
HEALTH_DISK_REQUIRED = False

# Schneller Passwort-Hasher für Tests (PBKDF2 mit 870k Iterationen → MD5).
# Django's eigene Test-Suite nutzt die gleiche Strategie.
# PBKDF2 bleibt als Fallback, damit bestehende Hashes in der Dev-DB verifiziert werden können.
PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.MD5PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2PasswordHasher",
]

# Rate-Limiting in Tests deaktivieren (E2E-Tests machen viele Logins auf einer IP)
RATELIMIT_ENABLE = False

# Refs #1775: Djangos LocMem-Default deckelt auf ``MAX_ENTRIES = 300`` und
# verwirft bei Ueberschreitung jeden dritten Eintrag (``CULL_FREQUENCY = 3``).
# Die Tests, die das Rate-Limit gezielt aktivieren, legen ihren Zaehler in
# denselben Cache — faellt er einer Verdraengung zum Opfer, beginnt die
# Zaehlung bei null und der Test sieht statt 429 eine 200. Genau so fiel
# ``test_auth.TestRateLimiting.test_rate_limit_blocks_after_threshold`` im
# Parallel-Lauf einmalig aus: ein Flake, der wie ein echter Ratelimit-Ausfall
# aussieht und beim Nachlauf verschwindet. Ein grosszuegiges Limit kostet im
# Testlauf nichts (prozess-lokales Dict, das der Prozess ohnehin wegwirft).
# Der Regressionstest dazu: ``test_rate_limit_zaehler_ueberlebt_cache_druck``.
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "OPTIONS": {"MAX_ENTRIES": 100_000},
    }
}

# Tests laufen ohne collectstatic — einfachen Storage ohne Manifest verwenden
STORAGES = {
    "staticfiles": {
        "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage",
    },
}
