"""Shift times that are already stored survive export, backup and restore (#3353).

The administration accepts seconds and equal bounds. Such a stored shift must
not block the configuration export or the backup that precedes every package
import, and the own backup must bring the times back unchanged. Packages from
other sources stay limited to minutes.
"""

from datetime import time

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.urls import reverse

from core.models import TimeFilter
from core.packages.loader import load_package
from core.packages.schema import PackageValidationError, parse_package
from core.packages.yaml_io import safe_load_unique
from core.services.packages.export import export_package, package_to_yaml

pytestmark = pytest.mark.django_db

PRECISE = [
    pytest.param(time(8, 0, 30), time(16), id="seconds"),
    pytest.param(time(16), time(23, 59, 59, 999999), id="microseconds"),
]
ACTIVE = pytest.mark.parametrize("is_active", [True, False], ids=["active", "inactive"])


def _bounds(facility):
    return list(TimeFilter.objects.for_facility(facility).values_list("label", "start_time", "end_time", "is_active"))


def _round_trip(facility, second_facility, **options):
    content = package_to_yaml(export_package(facility, **options))
    load_package(second_facility, parse_package(safe_load_unique(content)))
    return _bounds(second_facility)


def _preview(client, url, content, on_existing="update"):
    upload = client.post(url, {"action": "upload", "file": SimpleUploadedFile("config.yaml", content)})
    options = {"scope": "all", "on_existing": on_existing, "include_time_filters": "on"}
    return client.post(url, {"action": "preview", "draft": upload.context["draft_token"], **options})


def _import_and_restore(client, url, shift):
    """Apply a package that changes the shift, then apply the backup taken before it."""
    package = (
        f'schema_version: 2\ntime_filters:\n  - label: {shift.label}\n    start_time: "10:00"\n    end_time: "11:00"\n'
    )
    preview = _preview(client, url, package.encode())
    draft = {"draft": preview.context["draft_token"]}
    backup = client.post(url, {**draft, "action": "backup"}).content
    client.post(url, {**draft, "action": "confirm"})
    shift.refresh_from_db()
    assert (shift.start_time, shift.end_time) == (time(10), time(11))
    restore = _preview(client, url, backup)
    client.post(url, {"action": "confirm", "draft": restore.context["draft_token"]})
    shift.refresh_from_db()


@ACTIVE
@pytest.mark.parametrize("backup", [False, True], ids=["export", "backup"])
@pytest.mark.parametrize(("start", "end"), PRECISE)
def test_precise_times_survive_the_package_round_trip(facility, second_facility, start, end, backup, is_active):
    TimeFilter.objects.create(facility=facility, label="Shift", start_time=start, end_time=end, is_active=is_active)

    assert _round_trip(facility, second_facility, same_facility_backup=backup) == [("Shift", start, end, is_active)]


@ACTIVE
@pytest.mark.parametrize(("start", "end"), PRECISE)
def test_import_over_precise_times_can_be_restored(client, admin_user, facility, start, end, is_active):
    shift = TimeFilter.objects.create(
        facility=facility, label="Shift", start_time=start, end_time=end, is_active=is_active
    )
    client.force_login(admin_user)

    _import_and_restore(client, reverse("core:config_package_import"), shift)

    assert (shift.start_time, shift.end_time, shift.is_active) == (start, end, is_active)


@pytest.mark.parametrize("on_existing", ["keep", "update", "copy"])
def test_own_backup_passes_the_preview_in_every_mode(client, admin_user, facility, on_existing):
    TimeFilter.objects.create(facility=facility, label="Shift", start_time=time(8, 0, 30), end_time=time(16))
    client.force_login(admin_user)
    content = package_to_yaml(export_package(facility, same_facility_backup=True)).encode()

    preview = _preview(client, reverse("core:config_package_import"), content, on_existing)

    assert preview.status_code == 200
    assert preview.context["draft_token"]
    assert _bounds(facility) == [("Shift", time(8, 0, 30), time(16), True)]


@pytest.mark.parametrize("language", ["de", "en"])
@pytest.mark.parametrize(
    ("stored", "wanted", "shown"),
    [
        pytest.param(time(8), "08:00:30", "08:00:00 → 08:00:30", id="only-the-seconds-change"),
        pytest.param(time(8, 0, 30), "08:00", "08:00:30 → 08:00:00", id="seconds-removed"),
        pytest.param(time(8, 0, 30), "09:00:30", "08:00:30 → 09:00:30", id="same-seconds"),
        pytest.param(time(8, 0, 0, 5), "08:00", "08:00:00.000005 → 08:00:00.000000", id="microseconds"),
    ],
)
def test_preview_shows_seconds_that_matter(client, admin_user, facility, language, stored, wanted, shown):
    TimeFilter.objects.create(facility=facility, label="Shift", start_time=stored, end_time=time(16))

    assert f'</dt> <dd class="inline break-words">{shown}</dd>' in _times_preview(client, admin_user, language, wanted)


@pytest.mark.parametrize(("language", "shown"), [("de", "08:00 → 09:15"), ("en", "8 a.m. → 9:15 a.m.")])
def test_preview_keeps_whole_minutes_short(client, admin_user, facility, language, shown):
    TimeFilter.objects.create(facility=facility, label="Shift", start_time=time(8), end_time=time(16))

    assert f">{shown}</dd>" in _times_preview(client, admin_user, language, "09:15")


def _times_preview(client, admin_user, language, start_time):
    admin_user.preferred_language = language
    admin_user.save()
    client.force_login(admin_user)
    content = (
        "schema_version: 2\npackage:\n  name: Backup\n  origin: facility\ntime_filters:\n"
        f'  - label: Shift\n    start_time: "{start_time}"\n    end_time: "16:00"\n'
    )
    response = _preview(client, reverse("core:config_package_import"), content.encode(), "update")
    assert response.status_code == 200
    return response.content.decode()


def test_commands_carry_precise_times_to_another_facility(facility, second_facility, tmp_path):
    TimeFilter.objects.create(facility=facility, label="Shift", start_time=time(8, 0, 30), end_time=time(16))
    path = tmp_path / "configuration.yaml"

    call_command("export_package", facility=str(facility.pk), output=str(path))
    assert 'start_time: "08:00:30"\n  end_time: "16:00"' in path.read_text(encoding="utf-8")
    call_command("load_package", facility=str(second_facility.pk), file=str(path))

    assert _bounds(second_facility) == [("Shift", time(8, 0, 30), time(16), True)]


# The origin stands in the uploaded file, so it may admit the seconds and nothing else.


def _errors(origin, **sections):
    raw = {"schema_version": 2, "package": {"name": "Upload", "origin": origin}, **sections}
    with pytest.raises(PackageValidationError) as caught:
        parse_package(raw)
    return caught.value.errors


@pytest.mark.parametrize(
    "value",
    [
        "24:00:00",
        "08:60:00",
        "08:00:60",
        "8:00:30",
        "08:00:3",
        "08:00:30.5",
        "08:00:30Z",
        "08:00:30+01:00",
        "08:00:30\n",
        "080030",
        28830,
        None,
    ],
)
def test_facility_origin_admits_only_valid_clock_times(value):
    windows = [{"label": "Shift", "start_time": value, "end_time": "16:00"}]
    assert [path for path, _message in _errors("facility", time_filters=windows)] == ["time_filters[0].start_time"]


def test_facility_origin_relaxes_no_other_check():
    sections = {
        "field_templates": [
            {"slug": "field", "name": "Field", "field_type": "unknown", "sensitivity": "none"},
            {"slug": "field", "name": "Field", "field_type": "text", "is_required": "yes"},
        ],
        "document_types": [
            {"slug": "Type 1", "name": "", "entity_type": "event"},
            {"slug": "type", "name": "Type", "field_refs": [{"template_slug": "missing"}], "extra": 1},
        ],
        "time_filters": [
            {"label": "Shift", "start_time": "08:00", "end_time": "16:00", "is_active": "yes"},
            {"label": "Shift", "start_time": "08:00", "end_time": "16:00", "sort_order": "1"},
            {"label": "", "start_time": "08:00"},
            {"label": "Extra", "start_time": "08:00", "end_time": "16:00", "facility": "other"},
        ],
        "quick_templates": [
            {"document_type": "missing", "name": "Preset"},
            {"document_type": "type", "name": "Preset", "prefilled_data": {"field": 1}},
        ],
        "unknown": [],
    }
    foreign = _errors("community", **sections)
    assert len(foreign) >= 14
    assert _errors("facility", **sections) == foreign


# Controls that already hold and must keep holding.


@ACTIVE
def test_import_over_equal_bounds_can_be_restored(client, admin_user, facility, second_facility, is_active):
    shift = TimeFilter.objects.create(
        facility=facility, label="Shift", start_time=time(9), end_time=time(9), is_active=is_active
    )
    assert _round_trip(facility, second_facility) == [("Shift", time(9), time(9), is_active)]
    client.force_login(admin_user)

    _import_and_restore(client, reverse("core:config_package_import"), shift)

    assert (shift.start_time, shift.end_time, shift.is_active) == (time(9), time(9), is_active)


@pytest.mark.parametrize("origin", [None, "community", "Facility", "facility "])
def test_other_packages_stay_limited_to_minutes(origin):
    raw = {
        "schema_version": 2,
        "time_filters": [{"label": "Shift", "start_time": "08:00:30", "end_time": "16:00"}],
    }
    if origin:
        raw["package"] = {"name": "Other", "origin": origin}
    with pytest.raises(PackageValidationError):
        parse_package(raw)
