"""Database state for the scans of the release workflow (``scripts/ci/release_database.py``, Refs #3121).

The dry run gets the state of the scan before the fast-forward as inputs. The release run reads it from the report of
the green dry run of the same commit; on Stage it ends red without one. No test reaches a network address.
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import io
import json
import os
import subprocess  # noqa: S404
import sys
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

pytestmark = pytest.mark.architecture

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "ci" / "release_database.py"
NOW = dt.datetime(2026, 12, 22, 12, 0, tzinfo=dt.UTC)
JUDGED = (NOW - dt.timedelta(hours=3)).isoformat()
DATABASE = f"mirror.gcr.io/aquasec/trivy-db@sha256:{'9' * 64}"
SHA = "a" * 40
TAG = "v9.9.9"
API = "https://api.example.invalid"
ENV = {
    "GITHUB_REPOSITORY": "anlaufstelle/stage",
    "GITHUB_SHA": SHA,
    "GITHUB_REF_NAME": TAG,
    "GITHUB_API_URL": API,
    "GITHUB_TOKEN": "t",
}


rd = None  # the script, loaded by the next fixture


@pytest.fixture(autouse=True, scope="module")
def _script():
    """The script is part of every export, so a missing one is an error and never a skip.

    It is loaded here and not on import: the tree of a mutation run has no scripts/, and an import error there would
    end the collection of all tests (test_architecture_guards_mutation_isolation.py).
    """
    global rd
    rd = _load()


def _load():
    spec = importlib.util.spec_from_file_location("release_database_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Stage:
    """Stand-in for the Actions API of Stage with one green dry run of ``SHA``."""

    def __init__(self):
        self.runs = [self.run(7)]
        self.artifacts = {7: [self.artifact(70)]}
        self.reports = {70: self.report()}
        self.urls: list[str] = []

    @staticmethod
    def run(number, **overrides):
        run = {
            "id": number,
            "run_number": number,
            "run_attempt": 1,
            "event": "workflow_dispatch",
            "head_branch": "main",
        }
        return run | {"head_sha": SHA, "status": "completed", "conclusion": "success"} | overrides

    @staticmethod
    def artifact(number, **overrides):
        return {"id": number, "name": f"image-scan-dry-run-{TAG}-{SHA}", "expired": False} | overrides

    @staticmethod
    def report(**overrides):
        report = {
            "result": "pass",
            "run": {"kind": "dry-run", "source_commit": SHA},
            "judged_at": JUDGED,
            "database": {"reference": DATABASE, "source": "given"},
        }
        return report | overrides

    def fetch(self, url):
        self.urls.append(url)
        assert url.startswith(f"{API}/repos/anlaufstelle/stage/actions/")
        path = url.split("/actions/", 1)[1]
        if path.startswith("workflows/release.yml/runs?"):
            return json.dumps({"total_count": len(self.runs), "workflow_runs": self.runs}).encode()
        kind, number, _ = path.split("/", 2)
        if kind == "runs":
            found = self.artifacts.get(int(number), [])
            return json.dumps({"total_count": len(found), "artifacts": found}).encode()
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("image-scan-report.json", json.dumps(self.reports[int(number)]))
        return buffer.getvalue()

    def state(self, now=NOW, **env):
        return rd.release_state("recorded", ENV | env, now, self.fetch)


class TestReleaseRun:
    def test_the_state_comes_from_the_green_dry_run_of_the_same_commit(self):
        stage = Stage()
        assert stage.state() == (DATABASE, JUDGED)
        assert f"head_sha={SHA}" in stage.urls[0] and "event=workflow_dispatch" in stage.urls[0]

    def test_without_a_dry_run_there_is_no_state(self):
        stage = Stage()
        stage.runs = []
        with pytest.raises(rd.NoStateError, match="no dry run"):
            stage.state()

    @pytest.mark.parametrize(
        "other",
        [{"head_sha": "b" * 40}, {"event": "push"}, {"head_branch": "rc/9.9.9"}],
        ids=["commit", "event", "ref"],
    )
    def test_a_run_of_another_commit_event_or_branch_does_not_count(self, other):
        """The listing is filtered by the API; the values are compared again."""
        stage = Stage()
        stage.runs = [stage.run(7, **other)]
        with pytest.raises(rd.NoStateError, match="no dry run"):
            stage.state()

    @pytest.mark.parametrize(
        "red",
        [{"conclusion": "failure"}, {"conclusion": "cancelled"}, {"status": "in_progress", "conclusion": None}],
        ids=["failure", "cancelled", "running"],
    )
    def test_a_red_or_unfinished_newest_run_is_not_replaced_by_an_older_green_one(self, red):
        stage = Stage()
        stage.runs = [stage.run(8, **red), stage.run(7)]
        with pytest.raises(rd.NoStateError, match="newest dry run 8"):
            stage.state()

    @pytest.mark.parametrize("artifacts", [[], [{"expired": True}], [{"name": f"image-scan-dry-run-v9.9.8-{SHA}"}]])
    def test_a_run_without_its_report_gives_no_state(self, artifacts):
        stage = Stage()
        stage.artifacts[7] = [stage.artifact(70, **overrides) for overrides in artifacts]
        with pytest.raises(rd.NoStateError, match="has no artifact"):
            stage.state()

    def test_the_report_of_the_last_attempt_counts(self):
        stage = Stage()
        stage.artifacts[7].append(stage.artifact(71))
        later = (NOW - dt.timedelta(hours=1)).isoformat()
        stage.reports[71] = stage.report(judged_at=later)
        assert stage.state() == (DATABASE, later)

    @pytest.mark.parametrize(
        "report",
        [
            {"result": "fail"},
            {"run": {"kind": "dry-run", "source_commit": "b" * 40}},
            {"run": {"kind": "local", "source_commit": SHA}},
        ],
        ids=["red", "other commit", "local"],
    )
    def test_the_report_itself_must_be_a_green_dry_run_of_the_commit(self, report):
        stage = Stage()
        stage.reports[70] = stage.report(**report)
        with pytest.raises(rd.NoStateError, match="not a green dry run"):
            stage.state()

    @pytest.mark.parametrize(
        "report",
        [{"database": {"reference": DATABASE, "source": "newest"}}, {"database": {}}, {"judged_at": None}],
        ids=["newest", "no reference", "no time"],
    )
    def test_a_dry_run_without_a_recorded_state_is_refused(self, report):
        stage = Stage()
        stage.reports[70] = stage.report(**report)
        with pytest.raises(rd.NoStateError, match="names no recorded database state"):
            stage.state()

    def test_a_foreign_reference_in_the_report_is_refused(self):
        stage = Stage()
        foreign = {"reference": f"ghcr.io/example/trivy-db@sha256:{'9' * 64}", "source": "given"}
        stage.reports[70] = stage.report(database=foreign)
        with pytest.raises(rd.scan_images.IncompleteScanError, match="is not <repo>@sha256"):
            stage.state()

    def test_the_verdict_counts_for_exactly_24_hours_however_fresh_the_dry_run_is(self):
        end = dt.datetime.fromisoformat(JUDGED) + dt.timedelta(hours=24)
        assert Stage().state(now=end) == (DATABASE, JUDGED)
        with pytest.raises(rd.scan_images.IncompleteScanError, match="older than 24 hours"):
            Stage().state(now=end + dt.timedelta(seconds=1))

    def test_a_truncated_listing_is_refused(self):
        def fetch(url):
            return json.dumps({"total_count": 101, "workflow_runs": [Stage.run(7)]}).encode()

        with pytest.raises(rd.NoStateError, match="truncated"):
            rd.release_state("recorded", ENV, NOW, fetch)

    @pytest.mark.parametrize("repository", ["anlaufstelle/app", "example-org/fork"])
    def test_outside_stage_the_scan_uses_the_newest_state_without_any_query(self, repository):
        """No dry run exists there, and the newest state is the stricter scan."""
        stage = Stage()
        assert stage.state(GITHUB_REPOSITORY=repository) == ("newest", "")
        assert stage.urls == []


class TestDryRunInputs:
    def test_the_inputs_are_passed_on(self):
        env = {"DATABASE": DATABASE, "JUDGED_AT": JUDGED}
        assert rd.release_state("given", env, NOW) == (DATABASE, JUDGED)

    @pytest.mark.parametrize(
        "change",
        [
            {"DATABASE": ""},
            {"DATABASE": "newest"},
            {"DATABASE": "mirror.gcr.io/aquasec/trivy-db:2"},
            {"DATABASE": DATABASE + "\ndatabase=x"},
            {"JUDGED_AT": ""},
            {"JUDGED_AT": (NOW - dt.timedelta(hours=24, seconds=1)).isoformat()},
            {"JUDGED_AT": (NOW + dt.timedelta(seconds=1)).isoformat()},
        ],
        ids=["no state", "newest", "tag", "newline", "no time", "expired", "future"],
    )
    def test_an_unusable_input_is_refused(self, change):
        with pytest.raises(rd.scan_images.IncompleteScanError):
            rd.release_state("given", {"DATABASE": DATABASE, "JUDGED_AT": JUDGED} | change, NOW)


class TestCommand:
    def _run(self, tmp_path, mode, **env):
        output = tmp_path / "output"
        result = subprocess.run(  # noqa: S603
            [sys.executable, str(SCRIPT), mode],
            env={"PATH": os.environ["PATH"], "GITHUB_OUTPUT": str(output)} | env,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        return result, output.read_text() if output.exists() else ""

    def test_given_values_become_step_outputs(self, tmp_path):
        judged = (dt.datetime.now(dt.UTC) - dt.timedelta(hours=1)).isoformat(timespec="seconds")
        result, output = self._run(tmp_path, "given", DATABASE=DATABASE, JUDGED_AT=judged)
        assert result.returncode == 0, result.stdout + result.stderr
        assert output == f"database={DATABASE}\njudged_at={judged}\n"

    def test_a_refusal_is_an_error_annotation_without_outputs(self, tmp_path):
        result, output = self._run(tmp_path, "given", DATABASE="", JUDGED_AT="")
        assert result.returncode == 1 and output == ""
        assert result.stdout.startswith("::error::No database state for the image scan: ")

    def test_an_unreachable_api_ends_red_without_the_token(self, tmp_path):
        env = ENV | {"GITHUB_API_URL": "http://127.0.0.1:9", "GITHUB_TOKEN": "secret-value"}
        result, output = self._run(tmp_path, "recorded", **env)
        assert result.returncode == 1 and output == ""
        assert "dry run not readable (URLError)" in result.stdout
        assert "secret-value" not in result.stdout + result.stderr


def test_the_token_does_not_follow_the_redirect_of_the_download():
    """The artifact download answers with a redirect to a storage host."""
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 -- http.server interface
            seen.append((self.path, self.headers.get("Authorization")))
            self.send_response(302 if self.path == "/zip" else 200)
            if self.path == "/zip":
                self.send_header("Location", f"http://127.0.0.1:{server.server_port}/storage")
            self.end_headers()
            self.wfile.write(b"" if self.path == "/zip" else b"content")

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        assert rd.fetcher("t")(f"http://127.0.0.1:{server.server_port}/zip") == b"content"
    finally:
        server.shutdown()
        server.server_close()
    assert seen == [("/zip", "Bearer t"), ("/storage", None)]
