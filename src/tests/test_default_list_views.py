"""Personal defaults load through the existing view path and never broaden silently."""

from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest
from django.core.exceptions import ValidationError
from django.db import connection, connections, transaction
from django.http import Http404
from django.urls import reverse

from core.models import Client, SavedListFilter
from core.services.saved_list_filters import (
    SavedFilterConflictError,
    make_definition,
    make_view_definition,
    mutate_saved_filter,
)

pytestmark = pytest.mark.django_db


def _view(facility, user, kind="clients", name="Meine Ansicht"):
    column = {"clients": "pseudonym", "events": "occurred_at", "cases": "title", "field_templates": "name"}[kind]
    return mutate_saved_filter(
        facility,
        user,
        kind,
        "create",
        name=name,
        definition=make_view_definition(kind, {}, facility, user, ["own:base:" + column]),
    )


def _set_default(facility, user, saved, operation="set_default", revision=None):
    return mutate_saved_filter(
        facility,
        user,
        saved.list_kind,
        operation,
        pk=saved.pk,
        revision=saved.revision if revision is None else revision,
    )


def test_default_replace_clear_copy_and_stale_revision(facility, staff_user, lead_user, other_facility):
    first = _view(facility, staff_user)
    second = _view(facility, staff_user, name="Andere Ansicht")
    _set_default(facility, staff_user, first)
    first.refresh_from_db()
    with pytest.raises(SavedFilterConflictError):
        _set_default(facility, staff_user, second, revision=0)
    first.refresh_from_db()
    assert first.is_default
    _set_default(facility, staff_user, second)
    first.refresh_from_db()
    second.refresh_from_db()
    assert not first.is_default and second.is_default
    copied = mutate_saved_filter(
        facility,
        staff_user,
        "clients",
        "copy",
        pk=second.pk,
        revision=second.revision,
        name="Kopie",
    )
    assert not copied.is_default
    for tenant, user in [(facility, lead_user), (other_facility, staff_user)]:
        with pytest.raises(Http404):
            _set_default(tenant, user, second)
    _set_default(facility, staff_user, second, "unset_default")
    assert not SavedListFilter.objects.filter(is_default=True).exists()
    legacy = mutate_saved_filter(
        facility,
        staff_user,
        "clients",
        "create",
        name="Nur Filter",
        definition=make_definition("clients", {}, facility, staff_user),
    )
    with pytest.raises(ValidationError):
        _set_default(facility, staff_user, legacy)


@pytest.mark.parametrize(
    "kind,route",
    [
        ("clients", "client_list"),
        ("events", "event_list"),
        ("cases", "case_list"),
        ("field_templates", "config_fieldtemplate_list"),
    ],
)
def test_empty_entry_uses_load_path_and_explicit_parameters_win(client, facility, admin_user, kind, route):
    saved = _view(facility, admin_user, kind)
    _set_default(facility, admin_user, saved)
    client.force_login(admin_user)
    url = reverse("core:" + route)
    load = reverse("core:saved_filter_load", kwargs={"list_kind": kind, "pk": saved.pk})
    assert client.get(url).url == load
    response = client.get(url, HTTP_HX_REQUEST="true")
    assert response.headers["HX-Redirect"] == load
    for params in (
        {"q": ""},
        {"page": "1"},
        {"unknown": "1"},
        {"no_default": "1"},
        {"saved": str(saved.pk)},
    ):
        assert client.get(url, params).status_code == 200
    session = client.session
    session["list_view_columns"] = {kind: {"identity": ["old"], "columns": [], "schema": "old"}}
    session.save()
    loaded = client.get(load)
    assert loaded.status_code == 302
    assert "saved=" in loaded.url
    assert kind not in client.session["list_view_columns"]
    detail = reverse("core:saved_filter_detail", kwargs={"list_kind": kind, "pk": saved.pk})
    for page in ("saved_filter_create", "saved_filter_edit"):
        kwargs = {"list_kind": kind, **({"pk": saved.pk} if page.endswith("edit") else {})}
        assert client.get(reverse("core:" + page, kwargs=kwargs), {"definition_kind": "view"}).status_code == 200
    assert client.get(detail).status_code == 200


def test_standalone_saved_selection_wins_over_another_default(client, facility, staff_user):
    default = _view(facility, staff_user)
    selected = _view(facility, staff_user, name="Ausdrücklich gewählt")
    _set_default(facility, staff_user, default)
    client.force_login(staff_user)
    response = client.get(reverse("core:client_list"), {"saved": str(selected.pk)})
    assert response.status_code == 200
    assert response.context["saved_filter_ui"]["selected"].pk == selected.pk
    editor_url = response.context["list_columns"]["configure_url"]
    back = parse_qs(urlsplit(editor_url).query)["back"][0]
    assert client.get(back).context["saved_filter_ui"]["selected"].pk == selected.pk
    default.refresh_from_db()
    assert default.is_default


def test_default_loads_filter_and_sort_and_can_be_reset(client, facility, staff_user):
    names = ["Anonym", "A-Ziel", "Z-Ziel"]
    for name in names:
        stage = "identified" if name != "Anonym" else "anonymous"
        Client.objects.create(facility=facility, pseudonym=name, contact_stage=stage)
    saved = mutate_saved_filter(
        facility,
        staff_user,
        "clients",
        "create",
        name="Nur bekannte Personen",
        definition=make_view_definition(
            "clients",
            {"stage": "identified", "sort": "-own:base:pseudonym"},
            facility,
            staff_user,
            ["own:base:pseudonym"],
        ),
    )
    _set_default(facility, staff_user, saved)
    client.force_login(staff_user)
    response = client.get(reverse("core:client_list"), follow=True)
    assert [item.pseudonym for item in response.context["clients"]] == ["Z-Ziel", "A-Ziel"]
    response = client.get(response.context["saved_filter_ui"]["reset_url"], follow=True)
    assert {item.pseudonym for item in response.context["clients"]} == set(names)


def test_stale_default_reaches_repair_and_deleted_default_stays_empty(client, facility, staff_user):
    saved = _view(facility, staff_user)
    _set_default(facility, staff_user, saved)
    client.force_login(staff_user)
    saved.definition_encrypted = {"__encrypted__": True, "value": "broken"}
    saved.save(update_fields=["definition_encrypted"])
    response = client.get(reverse("core:client_list"), follow=True)
    detail = reverse("core:saved_filter_detail", kwargs={"list_kind": "clients", "pk": saved.pk})
    assert response.redirect_chain[-1][0] == detail
    assert not response.context["valid"]
    saved.refresh_from_db()
    deleted = client.post(detail + "?stage=identified", {"operation": "delete", "revision": saved.revision})
    assert parse_qs(urlsplit(deleted.url).query) == {"no_default": ["1"]}
    assert not SavedListFilter.objects.filter(pk=saved.pk).exists()
    assert client.get(deleted.url).context["saved_filter_ui"]["selected"] is None


def test_default_post_actions_ignore_name_and_keep_explicit_reset(client, facility, staff_user):
    saved = _view(facility, staff_user)
    client.force_login(staff_user)
    detail = reverse("core:saved_filter_detail", kwargs={"list_kind": "clients", "pk": saved.pk})
    response = client.post(detail, {"operation": "set_default", "revision": saved.revision})
    assert response.status_code == 302
    saved.refresh_from_db()
    assert saved.is_default
    response = client.get(reverse("core:client_list"), {"no_default": "1"})
    assert parse_qs(urlsplit(response.context["saved_filter_ui"]["reset_url"]).query) == {"no_default": ["1"]}
    assert 'name="no_default" value="1"' in response.content.decode()
    cleared = client.post(detail, {"operation": "unset_default", "revision": saved.revision})
    assert cleared.status_code == 302
    assert client.get(reverse("core:client_list")).status_code == 200


def test_replacing_default_rolls_back_when_target_cannot_save(facility, staff_user, monkeypatch):
    first = _view(facility, staff_user)
    second = _view(facility, staff_user, name="Andere Ansicht")
    _set_default(facility, staff_user, first)
    original_save = SavedListFilter.save

    def fail_target(instance, *args, **kwargs):
        if instance.pk == second.pk:
            raise RuntimeError("write failed")
        return original_save(instance, *args, **kwargs)

    monkeypatch.setattr(SavedListFilter, "save", fail_target)
    with pytest.raises(RuntimeError, match="write failed"):
        _set_default(facility, staff_user, second)
    assert list(SavedListFilter.objects.filter(is_default=True).values_list("pk", flat=True)) == [first.pk]


@pytest.mark.django_db(transaction=True)
def test_standardwechsel_blockiert_konto_fremdschluessel_nicht(facility, staff_user):
    saved = _view(facility, staff_user)

    def set_default():
        try:
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute("SET LOCAL lock_timeout = '2s'")
                return _set_default(facility, staff_user, saved).is_default
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool, transaction.atomic(), connection.cursor() as cursor:
        # A concurrent copy holds the same account lock for its owner foreign key.
        cursor.execute("SELECT id FROM core_user WHERE id = %s FOR KEY SHARE", [staff_user.pk])
        assert pool.submit(set_default).result(timeout=4)


def test_older_app_can_still_insert_views_after_the_migration(facility, staff_user):
    saved = _view(facility, staff_user)
    with connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO core_savedlistfilter (
                id, owner_id, facility_id, list_kind, is_view, name_encrypted, definition_encrypted,
                revision, created_at, updated_at
            )
            SELECT %s, owner_id, facility_id, list_kind, is_view, name_encrypted, definition_encrypted,
                revision, created_at, updated_at FROM core_savedlistfilter WHERE id = %s
            RETURNING is_default
            """,
            [uuid4(), saved.pk],
        )
        assert cursor.fetchone() == (False,)
