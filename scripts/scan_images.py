#!/usr/bin/env python3
"""Vulnerability gate for the app image and the production third-party images.

The dependency gates check the Python and npm lock files. The shipped images
carry more: Debian packages of the app image, the programs supercronic and
Caddy compiled into it (Go, each with its own modules) and the third-party
images of ``docker-compose.prod.yml`` (PostgreSQL, Redis, ClamAV). This script
scans all of them with Trivy and decides on the result.

How it scans
============
* Trivy runs as a container image pinned by digest (``TRIVY_IMAGE``; the
  environment variable ``IMAGE_SCAN_TRIVY_IMAGE`` may replace it, but must be
  pinned by digest as well).
* Every run downloads the vulnerability database again: a state left in the
  cache of the output directory is deleted first, and a database this run did
  not download is refused. The scans then use exactly that database
  (``--skip-db-update``). A database older than ``MAX_DB_AGE_HOURS`` is
  refused. Trivy version, database timestamps and age are part of the report.
* The database is always loaded by digest. A run without ``--database`` asks the
  first reachable repository of ``DB_REPOSITORIES`` for its newest state,
  resolves the digest and loads exactly that. The report names the whole
  reference (``database.reference``): the digest of one state differs between
  the registries, so the registry belongs to it. ``judged_at`` is the time right
  before the lookup; whatever is published later is unknown to this verdict.
* ``--database <repo>@sha256:<digest>`` loads the state an earlier scan recorded.
  Another repository, a tag, or a digest that can no longer be loaded is exit 2;
  such a run never switches to another repository or to the newest state.
* There are two time limits. A fresh scan refuses a database older than
  ``MAX_DB_AGE_HOURS``. A run with a given state takes the time of the verdict
  from the scan that recorded it (``--judged-at``, required with ``--database``)
  and refuses it after ``MAX_VERDICT_AGE_HOURS``; its own start or end never
  counts, and its report repeats the given time, so no later run renews the
  verdict. The database must not be younger than the verdict and must have met
  ``MAX_DB_AGE_HOURS`` at that time. A time that is missing, has no UTC offset
  or lies in the future is exit 2.
* The release workflow always says which state it wants: its dry run needs a
  recorded one, its release run a recorded one or ``--database newest``
  (``scripts/ci/release_database.py`` decides). Without ``--database`` only a
  local run is accepted.
* Trivy gets ``TRIVY_TIMEOUT`` per run; its own default of five minutes is too
  short for the large images on a busy host.
* The published app image is given by digest (``--app-image
  <repo>@sha256:<digest>``). It is scanned once per platform (default
  ``linux/amd64`` and ``linux/arm64``); the architecture Trivy reports must
  match the platform. ``--require-app-image`` (release workflow) accepts only
  this form and turns a missing app image into exit 2.
* Before the release the image exists only locally. ``--build-app-image``
  (``make scan-images``, gate ``image-scan``) builds it from this source tree
  as the release workflow does: base images pulled again, final stage with its
  Debian upgrade never from the cache. It is built for the requested platforms
  the local builder supports; ``linux/amd64`` is mandatory, a missing
  ``linux/arm64`` is reported as "cannot be built here (not scanned)". The
  built image is removed after the scan. ``--local-app-image <ref>`` scans an
  image that already exists in the local Docker instead; the summary names its
  build time, because its Debian packages are as old as that. The decision rule is
  that of the published app image; the report marks the app image as local, and
  a local image is refused for the run kinds of the release workflow.
* Without any of these options only the third-party images are scanned, and
  the summary says that the app image was not scanned.
* Third-party images are read from ``docker-compose.prod.yml``; every one must
  be pinned by digest, and the file must name at least one. They are scanned on
  those requested platforms their index publishes (looked up with
  ``docker buildx imagetools inspect --raw``): ``linux/amd64`` is mandatory, a
  missing ``linux/arm64`` is reported as "not published (not scanned)". The app
  image must publish every requested platform.

Decision rule
=============
* Exit 0: every scan complete, no blocking finding.
* A finding at or above ``--level`` (default ``high``) blocks unless a valid
  exception covers it. In the app image (the image given with
  ``--app-image``, whatever its repository) a finding without a published fix
  does not block: it is counted and listed as unfixed. "Without a fix" means
  Trivy reports no fixed version (``FixedVersion`` absent or empty) and a
  no-fix ``Status`` (``NO_FIX_STATUSES``). Any other combination — status
  missing or unknown, ``fixed`` without a fixed version, a fixed version that
  is not a string — blocks and is marked "fix status unknown". An app
  finding with a fix blocks; the versioned exceptions file carries no entry
  for the app image.
  In third-party images a finding at or above the threshold blocks unless an
  exception covers it or it is in its grace period. A finding gets a grace
  period when it is below ``critical`` (``GRACE_MAX_SEVERITY``), has a published
  fix (a fixed version, the same test as for the app image) and its identifier
  was published (``PublishedDate``) after the build of the scanned image
  (``created`` of its image config): such an image predates the identifier, and
  it cannot be patched here. The finding then does not block until ``GRACE_DAYS``
  days after the publication (valid through that UTC day), which leaves the
  upstream maintainer time to rebuild and us time to take over the new digest.
  A finding without fix, with an unclear fix status, at ``critical``, known
  when the image was built, or without usable dates (missing, without offset,
  later than the scan, or a build date before ``EARLIEST_BUILD_DATE``, which
  the summary notes as a likely placeholder) gets no grace period. The app
  image has none.
* Exit 1: at least one blocking finding or an expired exception.
* Exit 2: the check is incomplete — exceptions file unusable (see below),
  app image given without a valid digest or
  missing despite ``--require-app-image``, app image not buildable or not
  present locally, database not downloaded by this run or too old, scanner
  image not pinned, no third-party image in the compose file, failed index lookup or a
  mandatory platform not published, docker/Trivy, database or registry error,
  unusable scanner output, wrong architecture, no ``os-pkgs`` result with at
  least one package, or no Go detection for ``/usr/local/bin/supercronic`` or
  ``/usr/local/bin/caddy`` in the app image. A coverage gap is never a clean
  result.
* Findings with severity ``UNKNOWN`` are listed as unrated and do not block.
* The summary line of every scan reads ``blocking n, excepted n, grace n (not
  blocking), unfixed n (not blocking), below threshold n, unrated n``; the JSON
  report carries the same lists per scan (``unfixed`` is always empty for
  third-party images, ``grace`` for the app image). A finding in its grace
  period carries ``grace_until``, a blocking one whose grace period has ended
  ``grace_ended``.

Exceptions live in ``scripts/image_scan_exceptions.json``: ``vulnerability``
(CVE/GHSA id), ``image`` (repository without tag/digest) and ``package`` (both
required, so an entry never covers an id in every image), ``target`` (the
binary, e.g. ``/usr/local/bin/gosu``; required to cover a finding outside the
OS packages), plus ``reason`` and ``expires`` (``YYYY-MM-DD``, valid through
that day, at most ``MAX_EXCEPTION_DAYS`` days after the current UTC date). An
expired entry fails the gate even if the finding is gone; an entry without
image or package or with a longer runtime makes the check incomplete (exit 2).

Reports: ``image-scan-report.json`` (machine-readable), ``image-scan-summary.txt``
(short text) and the raw Trivy output per scan in ``--out-dir``. The reports of
an earlier run are deleted at the start, so an incomplete run leaves none, only the
directory itself. One scan runs per ``--out-dir``: a second one ends at once with
exit 2 and touches nothing there. The lock lies on the directory itself and ends
with the process. Both name the
run kind (``--run-kind``: ``local``, ``dry-run`` for the dry run of the release
workflow before the tag push, ``release``) and the scanned source commit
(``--source-commit``, a full SHA; a malformed value is exit 2). A local run
reads the compose file, the exceptions and the build context from the working
tree. It records the commit only when the tree is exactly that commit; otherwise
the report says why no commit is recorded. The pre-tag check of the release
process accepts a scan only for the candidate commit it names.

Usage::

    python scripts/scan_images.py --app-image ghcr.io/anlaufstelle/app@sha256:<digest> \\
        --out-dir image-scan
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import fcntl
import hashlib
import json
import os
import re
import subprocess  # noqa: S404
import sys
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Trivy 0.76.1 (multi-arch index digest)
TRIVY_IMAGE = "aquasec/trivy@sha256:790fd66d1697395d8693d1acaa1ea702406a20f109b6fc7bac8db623eca6c06c"
# Guard against a pin accidentally reset to the all-zero placeholder.
PLACEHOLDER_DIGEST = "sha256:" + "0" * 64
APP_REPOSITORY = "ghcr.io/anlaufstelle/app"
APP_NOT_SCANNED = "not scanned here — required in the release workflow before signing"
COMPOSE_FILE = ROOT / "docker-compose.prod.yml"
EXCEPTIONS_FILE = ROOT / "scripts" / "image_scan_exceptions.json"
# An exception is a decision with a deadline, not a permanent waiver.
MAX_EXCEPTION_DAYS = 90
# Grace period for a third-party finding with a published fix whose identifier
# appeared after the image build, counted from the publication of the
# identifier: time for the upstream rebuild and the digest bump.
GRACE_DAYS = 14
# Highest severity that gets a grace period; ``critical`` always blocks.
GRACE_MAX_SEVERITY = "high"
# Earliest build date trusted for a grace period. ``created`` is set upstream;
# reproducible builds often fix it to a placeholder such as the Unix epoch,
# which would make every identifier look newer than the image. An older build
# date gives no grace period (the finding blocks as before) and is reported.
EARLIEST_BUILD_DATE = dt.datetime(2000, 1, 1, tzinfo=dt.UTC)
# Trivy publishes a new database several times a day. An older one means that the
# download returned a stale copy, and findings of the last hours would be missing.
MAX_DB_AGE_HOURS = 12
# Repositories of the vulnerability database, in the order a run without a given state asks them (the defaults
# of Trivy), and the tag of their newest state (the schema version). No other repository is accepted.
DB_REPOSITORIES = ("mirror.gcr.io/aquasec/trivy-db", "ghcr.io/aquasecurity/trivy-db")
DB_TAG = "2"
# Explicit request for the newest state; a run of the release workflow must not get it by a missing value.
NEWEST_DATABASE = "newest"
# A verdict is the full scan right before the fast-forward of a release. The dry run and the release run load
# its database state and stay bound to its time; findings published later go into the next release.
MAX_VERDICT_AGE_HOURS = 24
# Per Trivy run (database download, one image on one platform). Trivy itself gives up after five minutes, which a
# large image on a busy host exceeds; the run then ends as incomplete although nothing is wrong.
TRIVY_TIMEOUT = "30m"
DEFAULT_PLATFORMS = ("linux/amd64", "linux/arm64")
# Platform every image must be scanned on, whatever else it is published or buildable for.
MANDATORY_PLATFORM = "linux/amd64"
LOCAL_RUN = "local"
RUN_KINDS = (LOCAL_RUN, "dry-run", "release")
# Repository of the images this script builds, and the stage whose Debian
# packages must come from the mirrors instead of a cached layer.
LOCAL_BUILD_REPOSITORY = "anlaufstelle-image-scan"
PACKAGE_STAGE = "final"
REPORT_JSON = "image-scan-report.json"
REPORT_TEXT = "image-scan-summary.txt"
COMMIT_RE = re.compile(r"[0-9a-f]{40}")
SEVERITIES = ("low", "medium", "high", "critical")
# Go programs compiled in the Dockerfile; a report without one of them is incomplete.
APP_GO_PROGRAMS = ("usr/local/bin/supercronic", "usr/local/bin/caddy")
# Trivy ``Status`` values that state there is no fixed version (yet). Only
# together with an absent or empty ``FixedVersion`` does an app finding count as
# unfixed; anything else is not trusted and blocks.
NO_FIX_STATUSES = ("affected", "will_not_fix", "fix_deferred", "end_of_life", "under_investigation")
FIX_STATUS_UNKNOWN = "fix status unknown"
DIGEST_REF_RE = re.compile(r"^(?P<repo>[a-z0-9][a-z0-9._/:-]*?)(?::[\w.-]+)?@(?P<digest>sha256:[0-9a-f]{64})$")
IMAGE_LINE_RE = re.compile(r"^\s*image:\s*['\"]?(?P<ref>[^'\"\s#]+)", re.MULTILINE)


def _clock() -> dt.datetime:
    """Current time in UTC; the only clock of the gate."""
    return dt.datetime.now(dt.UTC)


class IncompleteScanError(Exception):
    """The scan could not be completed; the result must not count as clean."""


def parse_digest_ref(ref: str, what: str) -> tuple[str, str]:
    match = DIGEST_REF_RE.match(ref or "")
    if match is None:
        raise IncompleteScanError(f"{what} {ref!r} is not pinned by digest (<repo>@sha256:<64 hex>)")
    return match.group("repo"), match.group("digest")


def check_database_ref(ref: str) -> None:
    """Accept only ``<repo>@sha256:<digest>`` of a known database repository, without a tag."""
    repository, separator, digest = ref.partition("@sha256:")
    if repository not in DB_REPOSITORIES or not separator or re.fullmatch(r"[0-9a-f]{64}", digest) is None:
        raise IncompleteScanError(
            f"vulnerability database {ref!r} is not <repo>@sha256:<64 hex> of {' or '.join(DB_REPOSITORIES)}"
        )


def newest_database(repository: str) -> str:
    """Reference by digest of the newest database in ``repository``.

    The digest is that of the manifest the registry returned; a wrong one could not be loaded afterwards.
    """
    raw = _docker(["buildx", "imagetools", "inspect", "--raw", f"{repository}:{DB_TAG}"], f"lookup of {repository}")
    if not raw.strip():
        raise IncompleteScanError(f"lookup of {repository}: empty manifest")
    return f"{repository}@sha256:{hashlib.sha256(raw.encode()).hexdigest()}"


def compose_images(path: Path) -> list[str]:
    """Third-party images of the compose file; each must carry a digest."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise IncompleteScanError(f"compose file {path} unreadable ({exc})") from exc
    images: list[str] = []
    for ref in IMAGE_LINE_RE.findall(text):
        if APP_REPOSITORY in ref:
            continue
        parse_digest_ref(ref, f"third-party image in {path.name}")
        if ref not in images:
            images.append(ref)
    if not images:
        raise IncompleteScanError(f"no third-party images found in {path} — inventory empty or format changed")
    return images


def _docker(cmd: list[str], what: str) -> str:
    try:
        proc = subprocess.run(["docker", *cmd], capture_output=True, text=True, check=False)  # noqa: S603, S607
    except OSError as exc:
        raise IncompleteScanError(f"docker not available ({exc})") from exc
    except UnicodeDecodeError as exc:
        raise IncompleteScanError(f"{what}: output is not valid UTF-8 ({exc})") from exc
    if proc.returncode != 0:
        tail = "\n".join(proc.stderr.strip().splitlines()[-5:])
        raise IncompleteScanError(f"{what} exited with {proc.returncode}: {tail}")
    return proc.stdout


def tree_deviation(commit: str) -> str:
    """Why the working tree is not exactly ``commit``; empty if it is."""
    try:
        head, status = (
            subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True, check=True).stdout  # noqa: S603, S607
            for args in (["rev-parse", "HEAD"], ["status", "--porcelain", "--untracked-files=all"])
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        return f"working tree not comparable with {commit} ({type(exc).__name__})"
    if head.strip() != commit:
        return f"working tree is at {head.strip()}, not at {commit}"
    return f"working tree has uncommitted changes on top of {commit}" if status else ""


def published_platforms(ref: str) -> set[str]:
    """``os/architecture`` entries of the image index behind ``ref`` (attestations excluded)."""
    raw = _docker(["buildx", "imagetools", "inspect", "--raw", ref], f"index lookup of {ref}")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise IncompleteScanError(f"index of {ref} is not JSON ({exc})") from exc
    manifests = data.get("manifests") if isinstance(data, dict) else None
    if not isinstance(manifests, list) or not manifests:
        raise IncompleteScanError(f"{ref} is not a multi-platform index — published platforms unknown")
    platforms = set()
    for entry in manifests:
        platform = entry.get("platform") if isinstance(entry, dict) else None
        if isinstance(platform, dict) and platform.get("os") == "linux":
            platforms.add(f"linux/{platform.get('architecture')}")
    return platforms


def buildable_platforms() -> set[str]:
    """Platforms the local builder supports (``docker buildx inspect``; native ones carry a ``*``)."""
    raw = _docker(["buildx", "inspect"], "builder lookup")
    listed = re.findall(r"^Platforms:\s*(.+)$", raw, re.MULTILINE)
    return {name.strip().rstrip("*") for line in listed for name in line.split(",")}


def build_app_image(platform: str) -> str:
    """Build the app image of this source tree for one platform; returns its local tag.

    ``--pull`` and the uncached final stage match the release workflow. With a
    cached ``apt-get upgrade`` layer the scan would judge Debian packages of the
    day that layer was built, not the ones the release ships.
    """
    tag = f"{LOCAL_BUILD_REPOSITORY}:{_clock():%Y%m%dT%H%M%S}-{os.getpid()}-{platform.split('/')[1]}"
    options = ["--platform", platform, "--load", "--pull", "--no-cache-filter", PACKAGE_STAGE, "--tag", tag]
    build_arg = ["--build-arg", "DJANGO_SECRET_KEY=build-only-collectstatic"]
    _docker(["buildx", "build", *options, *build_arg, str(ROOT)], f"build of the app image for {platform}")
    return tag


def local_image(ref: str) -> tuple[str, str]:
    """Image ID and platform of an image in the local Docker."""
    raw = _docker(["image", "inspect", ref], f"lookup of the local image {ref}")
    try:
        data = json.loads(raw)[0]
        return data["Id"], f"{data['Os']}/{data['Architecture']}"
    except (json.JSONDecodeError, IndexError, KeyError, TypeError) as exc:
        raise IncompleteScanError(f"local image {ref}: unusable inspect output ({exc!r})") from exc


def _repository(ref: str) -> str:
    """Repository of a tagged or digested reference; a registry port is not a tag."""
    return re.sub(r":[^:/]+$", "", ref.split("@", 1)[0])


def _remove_built_image(ref: str) -> None:
    """Remove a tag this run created; a failure leaves the image behind but does not change the result."""
    try:
        _docker(["image", "rm", ref], f"removal of {ref}")
    except IncompleteScanError as exc:
        print(f"note: the scanned build stays in the local Docker — {exc}", file=sys.stderr)


@contextlib.contextmanager
def image_archive(ref: str, path: Path) -> Iterator[Path]:
    """The local image as an archive for the scanner, which gets no access to the Docker socket."""
    try:
        _docker(["image", "save", "--output", str(path), ref], f"export of the local image {ref}")
        yield path
    finally:
        path.unlink(missing_ok=True)


def _is_set(value: object) -> bool:
    """A field counts as set only as a non-blank string; str(None) would read as "None"."""
    return isinstance(value, str) and bool(value.strip())


def load_exceptions(path: Path, today: dt.date) -> list[dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise IncompleteScanError(f"exceptions file {path} unreadable ({exc})") from exc
    entries = data.get("exceptions") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        raise IncompleteScanError(f"exceptions file {path}: 'exceptions' list missing")
    parsed = []
    for index, entry in enumerate(entries):
        fields = ("vulnerability", "image", "package", "reason", "expires")
        if not isinstance(entry, dict) or any(not _is_set(entry.get(f)) for f in fields):
            raise IncompleteScanError(f"exceptions file {path}: entry {index} needs non-empty {', '.join(fields)}")
        try:
            expires = dt.date.fromisoformat(entry["expires"])
        except (TypeError, ValueError) as exc:
            raise IncompleteScanError(f"exceptions file {path}: entry {index} has no valid expiry date") from exc
        latest = today + dt.timedelta(days=MAX_EXCEPTION_DAYS)
        if expires > latest:
            raise IncompleteScanError(
                f"exceptions file {path}: entry {index} expires {expires.isoformat()}, more than "
                f"{MAX_EXCEPTION_DAYS} days after {today.isoformat()} (latest allowed: {latest.isoformat()})"
            )
        if "target" in entry and not _is_set(entry["target"]):
            raise IncompleteScanError(f"exceptions file {path}: entry {index}: target must be a non-empty string")
        parsed.append({**entry, "expires": expires})
    return parsed


class Trivy:
    def __init__(self, image: str, cache_dir: Path):
        self.image = image
        self.cache_dir = cache_dir

    def _run(self, *args: str, mounts: tuple[str, ...] = ()) -> str:
        cmd = ["run", "--rm", "-v", f"{self.cache_dir}:/trivy-cache"]
        for mount in mounts:
            cmd += ["-v", mount]
        docker_config = Path(os.environ.get("DOCKER_CONFIG", Path.home() / ".docker")) / "config.json"
        if docker_config.is_file():
            # Registry credentials for private images (e.g. right after the release push).
            cmd += ["-v", f"{docker_config}:/root/.docker/config.json:ro"]
        cmd += [self.image, *args]
        return _docker(cmd, f"trivy {args[0]}")

    def download_db(self, reference: str) -> None:
        # Trivy skips the download while the cached state counts as current.
        self._run("clean", "--cache-dir", "/trivy-cache", "--vuln-db")
        source = ("--download-db-only", "--db-repository", reference)
        self._run("image", "--cache-dir", "/trivy-cache", "--timeout", TRIVY_TIMEOUT, *source)

    def version(self) -> dict:
        raw = self._run("version", "--cache-dir", "/trivy-cache", "--format", "json")
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise IncompleteScanError(f"trivy version output is not JSON ({exc})") from exc
        db = data.get("VulnerabilityDB") if isinstance(data, dict) else None
        if not isinstance(db, dict) or not db.get("UpdatedAt") or not data.get("Version"):
            raise IncompleteScanError("trivy reports no version or no vulnerability database state")
        return data

    def scan(self, ref: str, platform: str) -> str:
        return self._run(
            "image",
            "--cache-dir",
            "/trivy-cache",
            "--skip-db-update",
            "--timeout",
            TRIVY_TIMEOUT,
            "--scanners",
            "vuln",
            "--list-all-pkgs",
            "--format",
            "json",
            "--platform",
            platform,
            ref,
        )

    def scan_archive(self, archive: Path) -> str:
        """Scan an image exported with ``docker image save``; it holds a single platform."""
        return self._run(
            "image",
            "--cache-dir",
            "/trivy-cache",
            "--skip-db-update",
            "--timeout",
            TRIVY_TIMEOUT,
            "--scanners",
            "vuln",
            "--list-all-pkgs",
            "--format",
            "json",
            "--input",
            "/app-image.tar",
            mounts=(f"{archive.resolve()}:/app-image.tar:ro",),
        )


def load_newest_database(trivy: Trivy) -> tuple[str, dt.datetime]:
    """Load the newest database of the first repository that delivers it; its reference and the time of the lookup."""
    failures = []
    for repository in DB_REPOSITORIES:
        looked_up = _clock()
        try:
            reference = newest_database(repository)
            trivy.download_db(reference)
        except IncompleteScanError as exc:
            failures.append(f"{repository}: {exc}")
            continue
        return reference, looked_up
    raise IncompleteScanError(f"no repository delivered the vulnerability database — {'; '.join(failures)}")


def analyse(raw: str, ref: str, role: str, platform: str) -> dict:
    """Validate one Trivy result and extract findings, Go binaries and coverage gaps."""
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise IncompleteScanError(f"{ref} ({platform}): scanner output is not JSON ({exc})") from exc
    if not isinstance(data, dict) or not isinstance(data.get("Metadata"), dict):
        raise IncompleteScanError(f"{ref} ({platform}): scanner output lacks metadata")
    results = data.get("Results") or []
    if not isinstance(results, list):
        raise IncompleteScanError(f"{ref} ({platform}): scanner results are not a list")
    arch = (data["Metadata"].get("ImageConfig") or {}).get("architecture")
    expected_arch = platform.split("/")[1]
    if arch != expected_arch:
        raise IncompleteScanError(f"{ref}: requested {platform}, scanner reports architecture {arch!r}")

    gaps = []
    os_results = [r for r in results if isinstance(r, dict) and r.get("Class") == "os-pkgs"]
    if not data["Metadata"].get("OS") or not any(r.get("Packages") for r in os_results):
        # --list-all-pkgs makes Trivy list the packages even when none is vulnerable.
        gaps.append("operating system packages not detected")
    findings, go_binaries = [], {}
    for result in results:
        if not isinstance(result, dict):
            raise IncompleteScanError(f"{ref} ({platform}): malformed scanner result")
        if result.get("Type") == "gobinary":
            go_binaries[str(result.get("Target"))] = [
                f"{p.get('Name')}@{p.get('Version')}" for p in result.get("Packages") or []
            ]
        for vuln in result.get("Vulnerabilities") or []:
            findings.append(
                {
                    "id": vuln.get("VulnerabilityID"),
                    "package": vuln.get("PkgName"),
                    "installed": vuln.get("InstalledVersion"),
                    # Trivy omits FixedVersion when there is no fix; keep any other value as
                    # reported so that decide() can reject a malformed one.
                    "fixed": "" if vuln.get("FixedVersion") is None else vuln.get("FixedVersion"),
                    "status": vuln.get("Status"),
                    "severity": str(vuln.get("Severity", "UNKNOWN")).lower(),
                    "target": result.get("Target"),
                    "class": result.get("Class"),
                    "published": vuln.get("PublishedDate"),
                }
            )
    if role == "app":
        for program in APP_GO_PROGRAMS:
            target = next((t for t in go_binaries if t.lstrip("/") == program), None)
            if target is None:
                gaps.append(f"/{program}: no Go binary detected")
            elif not go_binaries[target]:
                gaps.append(f"/{program}: Go binary detected without modules")
    created = (data["Metadata"].get("ImageConfig") or {}).get("created")
    return {"findings": findings, "go_binaries": go_binaries, "coverage_gaps": gaps, "image_created": created}


def _covers(entry: dict, finding: dict, repository: str, today: dt.date) -> bool:
    """Whether a valid exception covers a finding.

    Findings outside the OS packages (Go binaries, language packages) are only
    covered by an entry naming their target, so the same finding in another
    binary of the same image stays blocking.
    """
    if entry["vulnerability"] != finding["id"] or entry["expires"] < today:
        return False
    if entry["image"] != repository or entry["package"] != finding["package"]:
        return False
    target = str(entry.get("target", "")).lstrip("/")
    if finding.get("class") != "os-pkgs" and not target:
        return False
    return not target or target == str(finding.get("target") or "").lstrip("/")


def _fix_state(finding: dict) -> str:
    """``fixed``, ``unfixed`` or ``unknown`` for a finding (fail-closed).

    ``unfixed`` needs both signals Trivy gives for a missing fix: no fixed
    version and a status from ``NO_FIX_STATUSES``. A non-string fixed version,
    a missing or unknown status, or ``fixed`` without a fixed version is
    ``unknown`` and must block.
    """
    fixed = finding["fixed"]
    if not isinstance(fixed, str):
        return "unknown"
    if fixed.strip():
        return "fixed"
    return "unfixed" if finding.get("status") in NO_FIX_STATUSES else "unknown"


def _timestamp(value: object, now: dt.datetime) -> dt.datetime | None:
    """An ISO timestamp with offset that is not later than ``now``; otherwise ``None``."""
    if not _is_set(value):
        return None
    try:
        stamp = dt.datetime.fromisoformat(str(value))
    except ValueError:
        return None
    if stamp.tzinfo is None or stamp > now:
        return None
    return stamp


def verdict_time(value: str, now: dt.datetime) -> dt.datetime:
    """Time of a recorded verdict; refuses one that is unusable or older than ``MAX_VERDICT_AGE_HOURS``."""
    judged = _timestamp(value, now)
    if judged is None:
        raise IncompleteScanError(
            f"time of the verdict {value!r} is missing, unreadable, without UTC offset or in the future"
        )
    if now - judged > dt.timedelta(hours=MAX_VERDICT_AGE_HOURS):
        raise IncompleteScanError(
            f"verdict of {value} is older than {MAX_VERDICT_AGE_HOURS} hours — scan again before the fast-forward"
        )
    return judged


def database_age_hours(
    version: dict, started: dt.datetime, now: dt.datetime, judged: dt.datetime | None = None
) -> float:
    """Age of the vulnerability database in hours; refuses one that is too old or not from this run.

    For a recorded state the age is the one at the time of its verdict (``judged``), which must not lie before
    the database: a given time can therefore not be moved further than the age limit of a fresh scan allows.
    """
    db = version["VulnerabilityDB"]
    updated, downloaded = _timestamp(db.get("UpdatedAt"), now), _timestamp(db.get("DownloadedAt"), now)
    if updated is None or downloaded is None:
        raise IncompleteScanError(
            f"vulnerability database has no usable timestamps (updated {db.get('UpdatedAt')!r}, "
            f"downloaded {db.get('DownloadedAt')!r})"
        )
    if downloaded < started:
        raise IncompleteScanError(
            f"vulnerability database was not downloaded by this run (downloaded {db['DownloadedAt']}, "
            f"run started {started.isoformat(timespec='seconds')})"
        )
    if judged is not None and judged < updated:
        raise IncompleteScanError(
            f"vulnerability database (updated {db['UpdatedAt']}) is newer than the verdict of {judged.isoformat()}"
        )
    age = (judged or now) - updated
    if age > dt.timedelta(hours=MAX_DB_AGE_HOURS):
        if judged is not None:
            raise IncompleteScanError(
                f"vulnerability database (updated {db['UpdatedAt']}) was already older than {MAX_DB_AGE_HOURS} hours "
                f"at the time of the verdict ({judged.isoformat()})"
            )
        raise IncompleteScanError(
            f"vulnerability database is older than {MAX_DB_AGE_HOURS} hours (updated {db['UpdatedAt']}) — "
            "the download returned a stale copy, scan again later"
        )
    return round(age.total_seconds() / 3600, 1)


def grace_until(published: object, created: object, now: dt.datetime) -> dt.date | None:
    """Last day of the grace period of a finding, or ``None`` when it has none.

    Only an identifier published after the image was built gets one, ending
    ``GRACE_DAYS`` days after the publication (UTC date). A missing or
    implausible date gives none (fail-closed), so it never extends the window;
    a build date before ``EARLIEST_BUILD_DATE`` counts as implausible.
    """
    published_at, built_at = _timestamp(published, now), _timestamp(created, now)
    if published_at is None or built_at is None or built_at < EARLIEST_BUILD_DATE or published_at <= built_at:
        return None
    return published_at.astimezone(dt.UTC).date() + dt.timedelta(days=GRACE_DAYS)


def decide(scan: dict, exceptions: list[dict], level: str, now: dt.datetime) -> None:
    """Sort the findings of one scan into blocking, excepted, unfixed, below threshold and unrated.

    Only the app image (role ``app``) has the ``unfixed`` class: a finding at or
    above the threshold without a published fix (no fixed version and a no-fix
    status, see ``_fix_state``) is listed there and does not block, because
    no package update exists that a rebuild could pull in. An app finding whose
    fix status is unclear blocks with the reason "fix status unknown".
    Third-party images have no such class; there a finding without fix blocks
    unless an exception covers it. Only third-party images have the ``grace``
    class: a finding not covered by an exception, below ``critical``, with a
    published fix and published after the image build waits there until the end
    of its grace period (``grace_until``), after that it blocks with ``grace_ended``.
    A third-party build date before ``EARLIEST_BUILD_DATE`` is noted in ``build_date_note``.
    """
    today = now.date()
    threshold = SEVERITIES.index(level)
    for key in ("blocking", "excepted", "grace", "unfixed", "below_threshold", "unrated"):
        scan[key] = []
    built_at = _timestamp(scan.get("image_created"), now)
    if scan["role"] != "app" and built_at is not None and built_at < EARLIEST_BUILD_DATE:
        scan["build_date_note"] = (
            f"build date {scan['image_created']} is before {EARLIEST_BUILD_DATE.date().isoformat()}, "
            "likely a placeholder: no grace period"
        )
    for finding in scan.pop("findings"):
        severity = finding["severity"]
        if severity not in SEVERITIES:
            scan["unrated"].append(finding)
            continue
        if SEVERITIES.index(severity) < threshold:
            scan["below_threshold"].append(finding)
            continue
        if scan["role"] == "app":
            state = _fix_state(finding)
            if state == "unfixed":
                scan["unfixed"].append(finding)
                continue
            if state == "unknown":
                scan["blocking"].append(finding | {"blocking_reason": FIX_STATUS_UNKNOWN})
                continue
        match = next((e for e in exceptions if _covers(e, finding, scan["repository"], today)), None)
        if match is not None:
            scan["excepted"].append(finding | {"reason": match["reason"], "expires": match["expires"].isoformat()})
            continue
        grace_end = None
        if (
            scan["role"] != "app"
            and SEVERITIES.index(severity) <= SEVERITIES.index(GRACE_MAX_SEVERITY)
            and _fix_state(finding) == "fixed"
        ):
            grace_end = grace_until(finding.get("published"), scan.get("image_created"), now)
        if grace_end is None:
            scan["blocking"].append(finding)
        elif today <= grace_end:
            scan["grace"].append(finding | {"grace_until": grace_end.isoformat()})
        else:
            scan["blocking"].append(finding | {"grace_ended": grace_end.isoformat()})
    if scan["coverage_gaps"]:
        scan["result"] = "incomplete"
    else:
        scan["result"] = "fail" if scan["blocking"] else "pass"


def _line(finding: dict) -> str:
    fixed = f" fixed in {finding['fixed']}" if finding["fixed"] else " no fix"
    where = "" if finding.get("class") == "os-pkgs" else f" in /{str(finding.get('target') or '').lstrip('/')}"
    return f"{finding['id']} [{finding['severity']}] {finding['package']} {finding['installed']}{where}{fixed}"


def _blocking_line(finding: dict) -> str:
    """A blocking finding, with the reason when its fix status could not be trusted."""
    if finding.get("grace_ended"):
        return f"{_line(finding)} — grace period ended {finding['grace_ended']}"
    if finding.get("blocking_reason") != FIX_STATUS_UNKNOWN:
        return _line(finding)
    detail = f"status {finding.get('status')!r}, fixed version {finding['fixed']!r}"
    return f"{_line(finding)} — {FIX_STATUS_UNKNOWN} ({detail})"


def _app_image_lines(report: dict) -> list[str]:
    """What the app image of this report is, unless it is the published one."""
    app = report["app_image"]
    if not app["scanned"]:
        return [f"app image: {app['note']}"]
    if app["source"] == "registry":
        return []
    if app["source"] == "local-build":
        kind = "local build by this run"
    else:
        scans = [scan for scan in report["scans"] if scan["role"] == "app"]
        refs = sorted({scan["reference"] for scan in scans})
        built = sorted({str(scan["image_created"] or "not recorded") for scan in scans})
        kind = f"local image {', '.join(refs)}, not built by this run, build time {', '.join(built)}"
    reason = "cannot be built here" if app["source"] == "local-build" else "is not in the local image"
    lines = [f"app image: {kind}, not the published image"]
    return lines + [f"app image: {platform} {reason} (not scanned)" for platform in app["not_scanned"]]


def summary_text(report: dict) -> str:
    scope = "" if report["app_image"]["scanned"] else " (third-party images only)"
    given = report["database"]["source"] == "given"
    lines = [
        f"Image scan: {report['result'].upper()}{scope}",
        f"Run: {report['run']['kind']}, source commit {report['run']['source_commit'] or 'not recorded'}"
        + (f": {report['run']['deviation']}" if report["run"].get("deviation") else ""),
        f"Scanner: trivy {report['scanner']['version']} ({report['scanner']['image']})",
        f"Database: updated {report['database']['updated_at']}, downloaded {report['database'].get('downloaded_at')}, "
        f"age {report['database']['age_hours']} hours{' at the verdict' if given else ''} (at most {MAX_DB_AGE_HOURS})",
        f"Database reference: {report['database']['reference']} ({report['database']['source']})",
        f"Judged at: {report['judged_at']}, counts for a release until {report['valid_until']}",
        f"Scan time: {report['started_at']} – {report['finished_at']}",
        f"Threshold: {report['threshold']}",
        f"Grace period (third-party, up to {GRACE_MAX_SEVERITY}, with fix, published after the image build): "
        f"{report['grace_days']} days after publication",
    ]
    lines += _app_image_lines(report)
    lines += [f"{n['reference']}: not published for {n['platform']} (not scanned)" for n in report["not_published"]]
    for scan in report["scans"]:
        lines.append(
            f"[{scan['role']}] {scan['reference']} {scan['platform']} ({scan['architecture']}): {scan['result']} — "
            f"blocking {len(scan['blocking'])}, excepted {len(scan['excepted'])}, "
            f"grace {len(scan['grace'])} (not blocking), unfixed {len(scan['unfixed'])} (not blocking), "
            f"below threshold {len(scan['below_threshold'])}, unrated {len(scan['unrated'])}"
        )
        if scan.get("build_date_note"):
            lines.append(f"    NOTE {scan['build_date_note']}")
        lines += [f"    BLOCKING {_blocking_line(f)}" for f in scan["blocking"]]
        lines += [f"    excepted until {f['expires']}: {_line(f)} — {f['reason']}" for f in scan["excepted"]]
        lines += [f"    grace until {f['grace_until']}: {_line(f)}" for f in scan["grace"]]
        if scan["unfixed"]:
            lines.append("    UNFIXED (no fix published, not blocking):")
            lines += [f"      {_line(f)}" for f in scan["unfixed"]]
        lines += [f"    below threshold: {_line(f)}" for f in scan["below_threshold"]]
        lines += [f"    unrated: {_line(f)}" for f in scan["unrated"]]
        for target, modules in sorted(scan["go_binaries"].items()):
            lines.append(f"    go binary /{target.lstrip('/')}: {', '.join(modules) or '(no modules)'}")
        lines += [f"    COVERAGE GAP: {gap}" for gap in scan["coverage_gaps"]]
    lines += [f"EXPIRED exception: {e}" for e in report["expired_exceptions"]]
    return "\n".join(lines) + "\n"


def _check_app_image_options(args: argparse.Namespace) -> None:
    """One source for the app image at most; a local one never stands in for the published image."""
    if not (args.build_app_image or args.local_app_image):
        return
    if args.build_app_image and args.local_app_image:
        raise IncompleteScanError("local app image: --build-app-image and --local-app-image exclude each other")
    if args.app_image or args.require_app_image or args.run_kind != LOCAL_RUN:
        raise IncompleteScanError(
            "a local app image is not the published one: not together with --app-image or --require-app-image, "
            f"and only with --run-kind {LOCAL_RUN}"
        )


def _clear_reports(out_dir: Path) -> None:
    """Delete the reports of an earlier run; this run would otherwise leave them behind when incomplete."""
    for path in [out_dir / REPORT_JSON, out_dir / REPORT_TEXT, *out_dir.glob("trivy-[0-9]*.json")]:
        path.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Vulnerability scan of the app image and the compose images.")
    parser.add_argument("--app-image", default="", help="app image as <repo>@sha256:<digest>; empty = not scanned")
    parser.add_argument(
        "--require-app-image", action="store_true", help="fail if no app image is given (release workflow)"
    )
    parser.add_argument("--build-app-image", action="store_true", help="build the app image locally and scan it")
    parser.add_argument("--local-app-image", default="", help="scan this image of the local Docker as the app image")
    parser.add_argument("--out-dir", required=True, type=Path, help="directory for the reports")
    parser.add_argument("--compose", type=Path, default=COMPOSE_FILE)
    parser.add_argument("--exceptions", type=Path, default=EXCEPTIONS_FILE)
    parser.add_argument("--level", choices=SEVERITIES, default="high", help="lowest blocking severity")
    parser.add_argument("--platform", action="append", dest="platforms", help="repeatable; default amd64 + arm64")
    parser.add_argument(
        "--database",
        default="",
        help=f"recorded database state as <repo>@sha256:<digest>, or '{NEWEST_DATABASE}' (default of a local run)",
    )
    parser.add_argument("--judged-at", default="", help="time of the verdict (judged_at of the report) for --database")
    parser.add_argument("--run-kind", choices=RUN_KINDS, default=LOCAL_RUN, help="what the scan is for")
    parser.add_argument("--source-commit", default="", help="full SHA of the scanned source tree; empty = not recorded")
    args = parser.parse_args(argv)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    # A second scan would delete database and reports of the first (Refs #3379). The kernel drops the lock with the
    # process, also after a hard kill, and no docker child inherits it.
    folder = os.open(args.out_dir, os.O_RDONLY)
    try:
        try:
            fcntl.flock(folder, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            busy = isinstance(exc, BlockingIOError)
            reason = f"another scan is running in {args.out_dir}" if busy else f"cannot lock {args.out_dir} ({exc})"
            print(
                f"ERROR: image scan incomplete — {reason}; nothing was changed there. "
                "Wait for it or use another folder (--out-dir, IMAGE_SCAN_DIR)",
                file=sys.stderr,
            )
            return 2
        return _scan(args)
    finally:
        os.close(folder)


def _scan(args: argparse.Namespace) -> int:
    platforms = tuple(args.platforms or DEFAULT_PLATFORMS)
    now = _clock()
    today = now.date()
    started = now.isoformat(timespec="seconds")
    # First of all, so that a run that stops at any later point leaves a folder without a report. The release tooling
    # reads such a folder as a scan that is not green; without it an older green scan would still count (Refs #3121).
    _clear_reports(args.out_dir)

    built: list[str] = []
    app_not_scanned: list[str] = []
    try:
        _check_app_image_options(args)
        if args.source_commit and COMMIT_RE.fullmatch(args.source_commit) is None:
            raise IncompleteScanError(f"source commit {args.source_commit!r} is not a full lowercase commit SHA")
        judged = None
        if not args.database and args.run_kind != LOCAL_RUN:
            raise IncompleteScanError(f"--run-kind {args.run_kind} needs --database")
        if args.database == NEWEST_DATABASE and args.run_kind == "dry-run":
            raise IncompleteScanError("the dry run needs the recorded database state of the scan before it")
        if args.database not in ("", NEWEST_DATABASE):
            check_database_ref(args.database)
            judged = verdict_time(args.judged_at, now)
        elif args.judged_at:
            raise IncompleteScanError("--judged-at belongs to a recorded database state (--database)")
        trivy_image = os.environ.get("IMAGE_SCAN_TRIVY_IMAGE") or TRIVY_IMAGE
        _, trivy_digest = parse_digest_ref(trivy_image, "scanner image")
        if trivy_digest == PLACEHOLDER_DIGEST:
            raise IncompleteScanError("scanner image digest is still the placeholder — pin TRIVY_IMAGE first")
        images = [("third-party", ref) for ref in compose_images(args.compose)]
        if args.app_image:
            app_repo, _ = parse_digest_ref(args.app_image, "app image")
            if app_repo != APP_REPOSITORY:
                print(f"note: app image repository {app_repo} differs from {APP_REPOSITORY}", file=sys.stderr)
            images.insert(0, ("app", args.app_image))
        elif args.require_app_image:
            raise IncompleteScanError(
                "app image missing — --require-app-image needs --app-image <repo>@sha256:<digest>"
            )
        exceptions = load_exceptions(args.exceptions, today)
        # Third-party images are scanned on the platforms their index publishes;
        # linux/amd64 and, for the app image, every requested platform are mandatory.
        plan: list[tuple[str, str, list[str]]] = []
        not_published: list[dict] = []
        for role, ref in images:
            published = published_platforms(ref)
            required = set(platforms) if role == "app" else {MANDATORY_PLATFORM} & set(platforms)
            missing = sorted(required - published)
            if missing:
                raise IncompleteScanError(f"{ref} is not published for {', '.join(missing)}")
            scan_platforms = [p for p in platforms if p in published]
            if not scan_platforms:
                raise IncompleteScanError(f"{ref}: none of the requested platforms is published — nothing to scan")
            plan.append((role, ref, scan_platforms))
            not_published += [{"reference": ref, "platform": p} for p in platforms if p not in published]
        cache = args.out_dir / "trivy-cache"
        cache.mkdir(exist_ok=True)
        targets = [(role, ref, *parse_digest_ref(ref, role), p) for role, ref, scanned in plan for p in scanned]
        local_refs = [args.local_app_image] if args.local_app_image else []
        if args.build_app_image:
            supported = buildable_platforms()
            if MANDATORY_PLATFORM in platforms and MANDATORY_PLATFORM not in supported:
                raise IncompleteScanError(f"the local builder cannot build the app image for {MANDATORY_PLATFORM}")
            for platform in platforms:
                if platform in supported:
                    built.append(build_app_image(platform))
            local_refs = built
        if local_refs:
            local_targets = []
            for ref in local_refs:
                image_id, platform = local_image(ref)
                local_targets.append(("app", ref, _repository(ref), image_id, platform))
            app_not_scanned = [p for p in platforms if p not in {target[-1] for target in local_targets}]
            if MANDATORY_PLATFORM in app_not_scanned:
                raise IncompleteScanError(f"no local app image for {MANDATORY_PLATFORM}")
            targets = local_targets + targets
        trivy = Trivy(trivy_image, cache.resolve())
        if judged:
            database, judged_at = args.database, judged
            trivy.download_db(database)
        else:
            database, judged_at = load_newest_database(trivy)
        version = trivy.version()
        age_hours = database_age_hours(version, now, _clock(), judged)
        scans: list[dict] = []
        for role, ref, repo, digest, platform in targets:
            if ref in local_refs:
                with image_archive(ref, args.out_dir / f"app-image-{os.getpid()}.tar") as archive:
                    raw = trivy.scan_archive(archive)
            else:
                raw = trivy.scan(ref, platform)
            raw_name = f"trivy-{len(scans):02d}-{repo.replace('/', '_')}-{platform.split('/')[1]}.json"
            (args.out_dir / raw_name).write_text(raw, encoding="utf-8")
            scan = {
                "role": role,
                "reference": ref,
                "repository": repo,
                "digest": digest,
                "platform": platform,
                "architecture": platform.split("/")[1],
                "raw_report": raw_name,
            } | analyse(raw, ref, role, platform)
            decide(scan, exceptions, args.level, now)
            scans.append(scan)
    except IncompleteScanError as exc:
        print(f"ERROR: image scan incomplete — {exc}", file=sys.stderr)
        return 2
    finally:
        for ref in built:
            _remove_built_image(ref)

    expired = [
        f"{e['vulnerability']} ({e['image']}) expired on {e['expires'].isoformat()}"
        for e in exceptions
        if e["expires"] < today
    ]
    # The release workflow scans a fresh checkout; only a local run can start from an edited tree. Asked after the
    # scans, so an edit during the run counts as well.
    deviation = tree_deviation(args.source_commit) if args.source_commit and args.run_kind == LOCAL_RUN else ""
    results = {s["result"] for s in scans}
    overall = "incomplete" if "incomplete" in results else "fail" if ("fail" in results or expired) else "pass"
    db = version["VulnerabilityDB"]
    if args.app_image:
        app_image = {"scanned": True, "source": "registry"}
    elif local_refs:
        source = "local-build" if args.build_app_image else "local-image"
        app_image = {"scanned": True, "source": source, "not_scanned": app_not_scanned}
    else:
        # An app image was asked for, but none of the requested platforms can be built on this host.
        unbuilt = f"{', '.join(platforms)} cannot be built here (not scanned)"
        app_image = {"scanned": False, "note": unbuilt if args.build_app_image else APP_NOT_SCANNED}
    report = {
        "result": overall,
        "run": {"kind": args.run_kind, "source_commit": None if deviation else args.source_commit or None}
        | ({"deviation": deviation} if deviation else {}),
        "threshold": args.level,
        # The conditions of the scan, for the pre-tag check (Refs #3121): the requested platforms and the
        # exceptions file it read. The gate decision above does not depend on these fields.
        "platforms": list(platforms),
        "exceptions": {
            "file": str(args.exceptions),
            "sha256": hashlib.sha256(args.exceptions.read_bytes()).hexdigest(),
        },
        "grace_days": GRACE_DAYS,
        "started_at": started,
        "finished_at": _clock().isoformat(timespec="seconds"),
        "scanner": {"name": "trivy", "version": version["Version"], "image": trivy_image},
        "judged_at": judged_at.isoformat(timespec="seconds"),
        "valid_until": (judged_at + dt.timedelta(hours=MAX_VERDICT_AGE_HOURS)).isoformat(timespec="seconds"),
        "database": {
            "reference": database,
            "source": "given" if judged else NEWEST_DATABASE,
            "version": db.get("Version"),
            "updated_at": db.get("UpdatedAt"),
            "next_update": db.get("NextUpdate"),
            "downloaded_at": db.get("DownloadedAt"),
            "age_hours": age_hours,
        },
        "app_image": app_image,
        "not_published": not_published,
        "expired_exceptions": expired,
        "scans": scans,
    }
    (args.out_dir / REPORT_JSON).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    summary = summary_text(report)
    (args.out_dir / REPORT_TEXT).write_text(summary, encoding="utf-8")
    print(summary, end="")
    for scan in scans:
        for finding in scan["blocking"]:
            where = f"[{scan['role']}] {scan['reference']} {scan['platform']}"
            print(f"BLOCKING: {where}: {_blocking_line(finding)}", file=sys.stderr)
        for gap in scan["coverage_gaps"]:
            print(f"COVERAGE GAP: {scan['reference']} {scan['platform']}: {gap}", file=sys.stderr)
    for entry in expired:
        print(f"EXPIRED exception: {entry} — renew with a reason or remove it", file=sys.stderr)
    return {"pass": 0, "fail": 1, "incomplete": 2}[overall]


if __name__ == "__main__":
    sys.exit(main())
