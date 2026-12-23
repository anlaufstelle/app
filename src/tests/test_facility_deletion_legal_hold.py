"""A legal hold that is active already keeps its facility, and the admin says so (Refs #3360).

A guard of the model refuses the deletion of such a facility in the last
moment. The admin took that for an entry that arrived during the deletion and
asked for another attempt, which could never succeed. It now names the hold
before the confirmation. Its reason is never shown.
"""

import html
from datetime import timedelta

import pytest
from django.contrib import messages as message_levels
from django.contrib.admin.helpers import ACTION_CHECKBOX_NAME
from django.urls import reverse
from django.utils import timezone

from core.models import AuditLog, Facility, LegalHold, Organization
from tests._field_deletion_helpers import PROOF_FIELD, listing_proof, logged_deletions, response_notices

pytestmark = pytest.mark.django_db

REASON = "Dispute-4711"
REFUSED = {
    ("facility", "de"): "Diese Einrichtung lässt sich nicht löschen, weil dort eine aktive Aufbewahrungssperre "
    "besteht. Archivieren Sie die Einrichtung stattdessen.",
    ("facility", "en"): "This facility cannot be deleted because there is an active legal hold in it. Archive the "
    "facility instead.",
    ("organization", "de"): "Diese Organisation lässt sich nicht löschen, weil in einer ihrer Einrichtungen eine "
    "aktive Aufbewahrungssperre besteht. Archivieren Sie die Einrichtung stattdessen.",
    ("organization", "en"): "This organization cannot be deleted because there is an active legal hold in one of its "
    "facilities. Archive the facility instead.",
}
PASSED_OVER = {
    ("facility", "de"): "1 Einrichtung nicht gelöscht: Es besteht eine aktive Aufbewahrungssperre.",
    ("facility", "en"): "1 Facility not deleted: there is an active legal hold.",
    ("organization", "de"): "1 Organisation nicht gelöscht: Es besteht eine aktive Aufbewahrungssperre.",
    ("organization", "en"): "1 Organization not deleted: there is an active legal hold.",
}

languages = pytest.mark.parametrize("language", ["de", "en"])
models = pytest.mark.parametrize("model", ["facility", "organization"])


def _facility(name):
    """Without settings and audit entries, which nobody may delete in the admin."""
    return Facility.objects.create(organization=Organization.objects.create(name=f"{name} organization"), name=name)


@pytest.fixture
def held():
    return _facility("Held")


@pytest.fixture
def free():
    return _facility("Free")


@pytest.fixture
def hold(held, super_admin_user):
    def create(**values):
        return LegalHold.objects.create(
            facility=held,
            target_type="Client",
            target_id="00000000-0000-0000-0000-000000000001",
            reason=REASON,
            created_by=super_admin_user,
            **values,
        )

    return create


@pytest.fixture
def signed_in(client, super_admin_user, language):
    super_admin_user.preferred_language = language
    super_admin_user.save(update_fields=["preferred_language"])
    client.force_login(super_admin_user)
    return client


def _target(model, facility):
    return facility if model == "facility" else facility.organization


def _path(model, action, *args):
    return reverse(f"admin:core_{model}_{action}", args=args)


def _assert_kept(facility):
    assert Facility.objects.filter(pk=facility.pk, organization=facility.organization_id).exists()
    for target in (facility, facility.organization):
        assert logged_deletions(target.pk) == []
        assert not AuditLog.objects.filter(action=AuditLog.Action.CONFIG_DELETE, target_id=str(target.pk)).exists()


@languages
@models
@pytest.mark.parametrize("confirmed", [False, True], ids=["before the confirmation", "confirmed"])
def test_the_hold_is_named(signed_in, held, hold, model, language, confirmed):
    target = _target(model, held)
    path = _path(model, "delete", target.pk)
    if confirmed:
        assert signed_in.get(path).status_code == 200
    hold()

    response = signed_in.post(path, {"post": "yes"}) if confirmed else signed_in.get(path)

    assert (response.status_code, response.url) == (302, _path(model, "change", target.pk))
    assert response_notices(response) == [(message_levels.ERROR, REFUSED[model, language])]
    assert REASON not in signed_in.get(response.url).content.decode()
    _assert_kept(held)


def _choose(browser, model, *facilities, page=None):
    data = {
        "action": "delete_selected",
        ACTION_CHECKBOX_NAME: [str(_target(model, facility).pk) for facility in facilities],
    }
    if page is not None:
        data |= {"post": "yes", PROOF_FIELD: listing_proof(page)}
    return browser.post(_path(model, "changelist"), data)


@languages
@models
def test_a_bulk_deletion_names_what_stays_before_the_confirmation(signed_in, held, free, hold, model, language):
    hold()

    page = _choose(signed_in, model, held, free)

    assert page.status_code == 200
    assert page.context["kept_rows"] == [(_target(model, held), REFUSED[model, language])]
    text = html.unescape(page.content.decode())
    assert REFUSED[model, language] in text
    assert REASON not in text
    assert listing_proof(page)


@languages
@models
def test_a_bulk_deletion_passes_over_what_stays(signed_in, held, free, hold, model, language):
    """The hold arrives after the confirmation page listed both."""
    page = _choose(signed_in, model, held, free)
    hold()

    response = _choose(signed_in, model, held, free, page=page)

    assert response.status_code == 302
    notices = response_notices(response)
    assert (message_levels.WARNING, PASSED_OVER[model, language]) in notices
    assert sorted(level for level, _text in notices) == [message_levels.SUCCESS, message_levels.WARNING]
    _assert_kept(held)
    assert not Facility.objects.filter(pk=free.pk).exists()


@pytest.mark.parametrize("language", ["de"])
@models
@pytest.mark.parametrize(
    ("values", "active"),
    [
        (lambda: {"expires_at": timezone.localdate()}, True),
        (lambda: {"expires_at": timezone.localdate() - timedelta(days=1)}, False),
        (lambda: {"dismissed_at": timezone.now()}, False),
    ],
    ids=["last day", "expired", "lifted"],
)
def test_only_an_active_hold_counts(signed_in, held, hold, model, language, values, active):
    hold(**values())
    target = _target(model, held)

    response = signed_in.post(_path(model, "delete", target.pk), {"post": "yes"})

    assert response.status_code == 302
    [(level, _text)] = response_notices(response)
    assert level == (message_levels.ERROR if active else message_levels.SUCCESS)
    assert Facility.objects.filter(pk=held.pk).exists() is active


@pytest.mark.parametrize("language", ["de"])
@models
def test_a_hold_in_another_facility_does_not_count(signed_in, held, free, hold, model, language):
    hold()

    response = signed_in.post(_path(model, "delete", _target(model, free).pk), {"post": "yes"})

    assert [level for level, _text in response_notices(response)] == [message_levels.SUCCESS]
    assert not Facility.objects.filter(pk=free.pk).exists()
    _assert_kept(held)
