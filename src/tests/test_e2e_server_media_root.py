"""The AuthZ live audit backs up attachment files where the E2E server keeps them (Refs #3121).

The pytest process of the E2E suite loads ``anlaufstelle.settings.test``, which
gives every process its own media root. The gunicorn server of the suite runs
``anlaufstelle.settings.e2e`` and keeps ``BASE_DIR / "media"``. The audit must
back up and restore the ``.enc`` files of the server, not of the pytest
process, and must fail loudly when a file to back up is missing. No browser
and no server are started.
"""

import re
from pathlib import Path

import pytest
from django.conf import settings

from anlaufstelle.settings import base
from tests.e2e import _authz_audit_helpers as helpers
from tests.e2e import test_authz_audit as audit

SETTINGS_DIR = Path(base.__file__).resolve().parent


def test_server_media_root_is_the_one_of_the_e2e_settings():
    assert helpers.e2e_server_media_root() == Path(base.BASE_DIR) / "media"
    assert helpers.e2e_server_media_root() != Path(settings.MEDIA_ROOT)


@pytest.mark.parametrize("module", ["dev.py", "e2e.py"])
def test_e2e_settings_inherit_the_media_root_of_base(module):
    """``e2e_server_media_root`` reads ``base``; that only holds while dev and e2e keep its value."""
    source = (SETTINGS_DIR / module).read_text(encoding="utf-8")
    assert not re.search(r"^MEDIA_ROOT\s*=", source, re.MULTILINE)


def _row(facility_id, storage_filename):
    row = [None] * len(audit._ATTACHMENT_COLUMN_LIST)
    row[audit._ATTACHMENT_COL["facility_id"]] = facility_id
    row[audit._ATTACHMENT_COL["storage_filename"]] = storage_filename
    return tuple(row)


def test_attachment_path_points_into_the_server_media_root():
    path = audit._attachment_file_path(_row("f1", "abc.enc"))
    assert path == helpers.e2e_server_media_root() / "f1" / "abc.enc"


def test_backup_fails_loudly_when_the_file_is_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(helpers, "e2e_server_media_root", lambda: tmp_path)
    with pytest.raises(pytest.fail.Exception, match="abc.enc"):
        audit._backup_attachment_files([_row("f1", "abc.enc")], tmp_path / "backup")


def test_backup_copies_every_file(tmp_path, monkeypatch):
    monkeypatch.setattr(helpers, "e2e_server_media_root", lambda: tmp_path)
    (tmp_path / "f1").mkdir()
    (tmp_path / "f1" / "abc.enc").write_bytes(b"ciphertext")
    backup = tmp_path / "backup"
    backup.mkdir()
    audit._backup_attachment_files([_row("f1", "abc.enc")], backup)
    assert (backup / "abc.enc").read_bytes() == b"ciphertext"
