#!/usr/bin/env python3
"""Vulnerability database state for the image scan of ``release.yml`` (Refs #3121).

usage: release_database.py given|recorded

One verdict decides a release: the full scan right before the fast-forward of Stage. The dry run and the release
run load the database state of that scan, so a finding published in between cannot stop a release whose tags are
already public. Both jobs call this script before they build anything and hand its two outputs to
``scripts/scan_images.py``, which checks them again.

given     dry run: the state comes from the inputs of the manual start (``DATABASE``, ``JUDGED_AT``).
recorded  release run, started by the tag. In ``STAGE_REPOSITORY`` the state comes from the report of the dry run:
          the newest manual run of release.yml on main for exactly this commit must be green, and its report must be
          a green dry run of this commit that itself used a given state. Without such a run the release run ends
          red. Anywhere else no dry run exists; there the outputs ask for the newest state, which is the stricter
          scan: a finding published after the verdict of Stage stops a release there.

Values come from the environment only: ``GITHUB_REPOSITORY``, ``GITHUB_SHA``, ``GITHUB_REF_NAME``, ``GITHUB_API_URL``
and ``GITHUB_TOKEN`` (Actions: read). The outputs ``database`` and ``judged_at`` go to ``GITHUB_OUTPUT``.
Exit 0 = outputs written, 1 = no usable state.
"""

from __future__ import annotations

import datetime as dt
import http.client
import io
import json
import os
import sys
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import scan_images

STAGE_REPOSITORY = "anlaufstelle/stage"
Fetch = Callable[[str], bytes]


class NoStateError(Exception):
    """There is no recorded database state this run may use."""


def fetcher(token: str) -> Fetch:
    """GET with the token in an unredirected header: the artifact download leads to another host."""

    def fetch(url: str) -> bytes:
        request = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json"})  # noqa: S310
        request.add_unredirected_header("Authorization", f"Bearer {token}")
        with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310 -- API base of the runner
            return response.read()

    return fetch


def _listing(fetch: Fetch, url: str, key: str) -> list[dict]:
    answer = json.loads(fetch(url))
    items = answer[key]
    if len(items) < answer["total_count"]:
        raise NoStateError(f"listing of {key} is truncated ({len(items)} of {answer['total_count']})")
    return items


def dry_run_report(api: str, commit: str, tag: str, fetch: Fetch) -> dict:
    """Report of the newest dry run on Stage for this commit; anything but a green one is refused."""
    base = f"{api}/repos/{STAGE_REPOSITORY}/actions"
    query = f"event=workflow_dispatch&branch=main&head_sha={commit}&per_page=100"
    runs = [
        run
        for run in _listing(fetch, f"{base}/workflows/release.yml/runs?{query}", "workflow_runs")
        if (run["event"], run["head_branch"], run["head_sha"]) == ("workflow_dispatch", "main", commit)
    ]
    if not runs:
        raise NoStateError(f"no dry run of release.yml for {commit}: start it before the tag")
    run = max(runs, key=lambda run: (run["run_number"], run["run_attempt"]))
    if (run["status"], run["conclusion"]) != ("completed", "success"):
        raise NoStateError(
            f"newest dry run {run['id']} for {commit} is {run['conclusion'] or run['status']}, not green"
        )
    name = f"image-scan-dry-run-{tag}-{commit}"
    artifacts = [
        artifact
        for artifact in _listing(fetch, f"{base}/runs/{run['id']}/artifacts?name={name}&per_page=100", "artifacts")
        if artifact["name"] == name and artifact["expired"] is False
    ]
    if not artifacts:
        raise NoStateError(f"dry run {run['id']} has no artifact {name}")
    # A repeated attempt leaves its own artifact; the newest one belongs to the attempt judged above.
    artifact = max(artifacts, key=lambda artifact: artifact["id"])
    with zipfile.ZipFile(io.BytesIO(fetch(f"{base}/artifacts/{artifact['id']}/zip"))) as archive:
        report = json.loads(archive.read(scan_images.REPORT_JSON))
    if report["result"] != "pass" or report["run"] != {"kind": "dry-run", "source_commit": commit}:
        raise NoStateError(f"report of dry run {run['id']} is not a green dry run of {commit}")
    if report["database"].get("source") != "given" or not report.get("judged_at"):
        raise NoStateError(f"report of dry run {run['id']} names no recorded database state")
    return report


def release_state(mode: str, env: dict[str, str], now: dt.datetime, fetch: Fetch | None = None) -> tuple[str, str]:
    """Database reference and time of the verdict; ``newest`` without a time where no dry run exists."""
    if mode == "given":
        database, judged_at = env.get("DATABASE", ""), env.get("JUDGED_AT", "")
    elif env["GITHUB_REPOSITORY"] != STAGE_REPOSITORY:
        return scan_images.NEWEST_DATABASE, ""
    else:
        fetch = fetch or fetcher(env["GITHUB_TOKEN"])
        report = dry_run_report(env["GITHUB_API_URL"], env["GITHUB_SHA"], env["GITHUB_REF_NAME"], fetch)
        database, judged_at = report["database"]["reference"], report["judged_at"]
    scan_images.check_database_ref(database)
    return database, scan_images.verdict_time(judged_at, now).isoformat(timespec="seconds")


def main(argv: list[str]) -> int:
    if argv not in (["given"], ["recorded"]):
        print("usage: release_database.py given|recorded", file=sys.stderr)
        return 2
    try:
        database, judged_at = release_state(argv[0], dict(os.environ), dt.datetime.now(dt.UTC))
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
            output.write(f"database={database}\njudged_at={judged_at}\n")
    except (NoStateError, scan_images.IncompleteScanError) as error:
        reason = str(error)
    except (
        urllib.error.URLError,
        http.client.HTTPException,
        zipfile.BadZipFile,
        OSError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
    ) as error:
        # Name the kind of failure only: the message of an error could carry request details.
        code = getattr(error, "code", None)
        reason = f"dry run not readable ({type(error).__name__}{f' {code}' if code else ''})"
    else:
        print(f"Database state for the scan: {database}{f', judged at {judged_at}' if judged_at else ''}")
        return 0
    print(f"::error::No database state for the image scan: {reason}")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
