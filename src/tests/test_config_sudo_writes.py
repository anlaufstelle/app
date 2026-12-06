"""Configuration writes are refused without a sudo window.

The test settings switch sudo off so the RBAC matrix runs without a sudo
session. These tests switch it back on and really attempt each write: without
sudo the request must bounce to the sudo page and leave the stored
configuration untouched; with sudo the same request must take effect, which
proves the refused request carried a valid payload.
"""

import time
from urllib.parse import parse_qs, urlsplit

import pytest
from django.apps import apps
from django.urls import URLResolver, get_resolver, reverse

from core.models import DocumentType, DocumentTypeField, FieldCondition, FieldGroup, FieldTemplate
from core.services.security import SUDO_SESSION_KEY
from core.services.security.sudo_mode import RequireSudoModeMixin
from tests._authz_expectations import EXPECTATIONS
from tests._rbac_helpers import resolve_fixture_kwargs

pytestmark = pytest.mark.django_db

SUDO_CONFIG_POSTS = [
    exp for exp in EXPECTATIONS if exp.sudo and exp.category == "config" and any(m == "POST" for m, _ in exp.methods)
]

# Every sudo-guarded configuration write. A new route, or one that loses its
# guard, has to show up here on purpose.
CONFIGURATION_WRITES = frozenset(
    {
        "core:config_package_import",
        "core:config_package_catalog_select",
        "core:config_doctype_create",
        "core:config_doctype_copy",
        "core:config_doctype_update",
        "core:config_doctype_delete",
        "core:config_doctype_field_add",
        "core:config_doctype_field_remove",
        "core:config_fieldgroup_create",
        "core:config_fieldgroup_update",
        "core:config_fieldgroup_delete",
        "core:config_reorder_blocks",
        "core:config_reorder_fields",
        "core:config_move_field",
        "core:config_condition_create",
        "core:config_condition_update",
        "core:config_condition_delete",
        "core:config_fieldtemplate_create",
        "core:config_fieldtemplate_update",
        "core:config_fieldtemplate_delete",
        "core:config_fieldtemplate_toggle",
    }
)
# Sudo-guarded with a POST handler, but a POST without a package name ends in
# 404 before anything is written; the write goes through the catalog select.
CONFIGURATION_POSTS_WITHOUT_WRITE = frozenset({"core:config_package_catalog"})
# Configuration routes that accept POST on purpose without a sudo window. Sudo
# covers the structure of the documentation (types, field templates, their
# assignments, groups and conditions) and package import; these routes only
# touch convenience and display settings, each write is audited.
SUDO_FREE_CONFIG_POSTS = frozenset(
    {
        # Writes nothing but the CONFIG_EXPORT audit row; the YAML holds configuration, no client data.
        "core:config_package_export",
        # Order and visibility of report cards: display only, audited, no data changes.
        "core:config_report_reorder",
        # Columns and chart form of one report: display only, audited, reset is possible.
        "core:config_report_detail",
        # Quick templates only prefill unencrypted values of normal sensitivity; stored entries stay as they are.
        "core:config_quick_template_create",
        "core:config_quick_template_update",
        # Deleting a quick template leaves every documented entry untouched.
        "core:config_quick_template_delete",
        # Named time windows for views and handover; audited, no stored data changes.
        "core:config_time_filter_create",
        "core:config_time_filter_update",
        # Handover notes PROTECT their window, so a delete never takes notes with it.
        "core:config_time_filter_delete",
        # Hides or shows a window; reversible and audited.
        "core:config_time_filter_toggle",
    }
)

# Rows every configuration write would touch; seeded before each attempt so a
# write that slips through has something visible to change.
CONFIG_FIXTURES = ("doc_type_contact", "field_template", "doc_type_field", "field_group", "field_condition")


def _stored_state():
    """Every row of every core model, keyed by model label."""
    return {
        model._meta.label: list(model._base_manager.order_by("pk").values())
        for model in apps.get_app_config("core").get_models()
    }


def _assert_sudo_bounce(response, *, htmx):
    if htmx:
        assert response.status_code == 200
        target = urlsplit(response.headers["HX-Redirect"])
    else:
        assert response.status_code == 302
        target = urlsplit(response.url)
    assert target.path == reverse("sudo_mode")
    assert parse_qs(target.query)["next"][0].startswith("/")


def _grant_sudo(client):
    session = client.session
    session[SUDO_SESSION_KEY] = int(time.time()) + 300
    session.save()


def _routes(patterns, prefix="", namespace=""):
    for pattern in patterns:
        if isinstance(pattern, URLResolver):
            inner = f"{namespace}:{pattern.namespace}".strip(":") if pattern.namespace else namespace
            yield from _routes(pattern.url_patterns, prefix + str(pattern.pattern), inner)
        else:
            yield prefix + str(pattern.pattern), f"{namespace}:{pattern.name}".strip(":"), pattern.callback


def _sudo_guarded_config_posts():
    """Configuration routes whose view carries the sudo mixin and handles POST."""
    names = set()
    for route, name, callback in _routes(get_resolver().url_patterns):
        view_class = getattr(callback, "view_class", None)
        if (
            route.startswith("config/")
            and view_class is not None
            and issubclass(view_class, RequireSudoModeMixin)
            and hasattr(view_class, "post")
        ):
            names.add(name)
    return names


def _config_routes_accepting_post():
    """Configuration routes whose view takes POST; a function view counts, its methods are unknown."""
    names = set()
    for route, name, callback in _routes(get_resolver().url_patterns):
        view_class = getattr(callback, "view_class", None)
        if route.startswith("config/") and (view_class is None or hasattr(view_class, "post")):
            names.add(name)
    return names


def test_every_config_post_route_is_guarded_or_deliberately_sudo_free():
    """A new configuration write without a sudo window must not slip in unnoticed."""
    known = CONFIGURATION_WRITES | CONFIGURATION_POSTS_WITHOUT_WRITE | SUDO_FREE_CONFIG_POSTS
    found = _config_routes_accepting_post()
    unlisted = sorted(found - known)
    assert not unlisted, (
        f"Configuration routes accepting POST without a decision: {unlisted}. Either add "
        "RequireSudoModeMixin, sudo=True in tests/_authz_expectations.py and the route to "
        "CONFIGURATION_WRITES, or add it to SUDO_FREE_CONFIG_POSTS with the reason it needs no sudo window."
    )
    assert not sorted(known - found), f"Listed routes that no longer accept POST: {sorted(known - found)}"
    assert not CONFIGURATION_WRITES & SUDO_FREE_CONFIG_POSTS


def test_the_guarded_set_is_exactly_the_configuration_writes():
    """Dropping an entry, or its sudo flag, from the authz table turns this red."""
    assert {exp.url_name for exp in SUDO_CONFIG_POSTS} == CONFIGURATION_WRITES


def test_the_configuration_writes_are_exactly_the_sudo_guarded_config_views():
    """A new guarded config view, or a view that loses its guard, turns this red."""
    assert _sudo_guarded_config_posts() - CONFIGURATION_POSTS_WITHOUT_WRITE == CONFIGURATION_WRITES


@pytest.mark.parametrize("exp", SUDO_CONFIG_POSTS, ids=[exp.url_name for exp in SUDO_CONFIG_POSTS])
@pytest.mark.parametrize("htmx", [False, True], ids=["page", "htmx"])
def test_config_post_without_sudo_bounces_and_keeps_the_configuration(client, admin_user, settings, request, exp, htmx):
    settings.SUDO_MODE_ENABLED = True
    for name in CONFIG_FIXTURES:
        request.getfixturevalue(name)
    url = reverse(exp.url_name, kwargs=resolve_fixture_kwargs(exp.url_kwargs, request) or None)
    client.force_login(admin_user)
    before = _stored_state()
    assert before["core.FieldTemplate"] and before["core.FieldCondition"]

    headers = {"HTTP_HX_REQUEST": "true"} if htmx else {}
    response = client.post(url, {}, **headers)

    _assert_sudo_bounce(response, htmx=htmx)
    assert _stored_state() == before


def _field_template_delete(facility, **_):
    template = FieldTemplate.objects.create(facility=facility, name="Unused", field_type="text")
    return (
        reverse("core:config_fieldtemplate_delete", kwargs={"pk": template.pk}),
        {},
        lambda: FieldTemplate.objects.filter(pk=template.pk).exists(),
        True,
    )


def _field_template_toggle(field_template, **_):
    return (
        reverse("core:config_fieldtemplate_toggle", kwargs={"pk": field_template.pk}),
        {"active": "0"},
        lambda: FieldTemplate.objects.get(pk=field_template.pk).is_active,
        True,
    )


def _field_template_create(facility, **_):
    data = {"name": "Created under sudo", "field_type": "text", "options_json": "[]", "is_active": "on"}
    return (
        reverse("core:config_fieldtemplate_create"),
        data,
        lambda: FieldTemplate.objects.filter(facility=facility, name=data["name"]).exists(),
        False,
    )


def _doctype_delete(facility, **_):
    doc_type = DocumentType.objects.create(facility=facility, name="Unused type")
    return (
        reverse("core:config_doctype_delete", kwargs={"pk": doc_type.pk}),
        {},
        lambda: DocumentType.objects.filter(pk=doc_type.pk).exists(),
        True,
    )


def _doctype_field_add(doc_type_contact, field_template, **_):
    return (
        reverse("core:config_doctype_field_add", kwargs={"pk": doc_type_contact.pk}),
        {"field_template": str(field_template.pk)},
        lambda: DocumentTypeField.objects.filter(
            document_type=doc_type_contact, field_template=field_template
        ).exists(),
        False,
    )


def _doctype_field_remove(doc_type_contact, doc_type_field, **_):
    return (
        reverse("core:config_doctype_field_remove", kwargs={"pk": doc_type_contact.pk, "dtf_pk": doc_type_field.pk}),
        {},
        lambda: DocumentTypeField.objects.filter(pk=doc_type_field.pk).exists(),
        True,
    )


def _fieldgroup_delete(doc_type_contact, field_group, **_):
    return (
        reverse("core:config_fieldgroup_delete", kwargs={"pk": doc_type_contact.pk, "group_pk": field_group.pk}),
        {},
        lambda: FieldGroup.objects.filter(pk=field_group.pk).exists(),
        True,
    )


def _condition_delete(doc_type_contact, field_condition, **_):
    return (
        reverse(
            "core:config_condition_delete",
            kwargs={"pk": doc_type_contact.pk, "condition_pk": field_condition.pk},
        ),
        {},
        lambda: FieldCondition.objects.filter(pk=field_condition.pk).exists(),
        True,
    )


def _reorder_fields(facility, doc_type_contact, **_):
    group = FieldGroup.objects.create(document_type=doc_type_contact, name="Ordered")
    first, second = (
        DocumentTypeField.objects.create(
            document_type=doc_type_contact,
            field_template=FieldTemplate.objects.create(facility=facility, name=f"Ordered {n}", field_type="text"),
            field_group=group,
            sort_order=n,
        )
        for n in (0, 1)
    )
    return (
        reverse("core:config_reorder_fields", kwargs={"pk": doc_type_contact.pk}),
        {"group": str(group.pk), "order": [str(second.pk), str(first.pk)]},
        lambda: DocumentTypeField.objects.get(pk=first.pk).sort_order == 0,
        True,
    )


def _move_field(doc_type_contact, **_):
    target = FieldGroup.objects.create(document_type=doc_type_contact, name="Target")
    moved = doc_type_contact.fields.filter(field_group__isnull=True).first()
    return (
        reverse("core:config_move_field", kwargs={"pk": doc_type_contact.pk}),
        {"moved": str(moved.pk), "group": str(target.pk), "order": [str(moved.pk)]},
        lambda: DocumentTypeField.objects.get(pk=moved.pk).field_group_id == target.pk,
        False,
    )


WRITES = {
    "fieldtemplate_delete": _field_template_delete,
    "fieldtemplate_toggle": _field_template_toggle,
    "fieldtemplate_create": _field_template_create,
    "doctype_delete": _doctype_delete,
    "doctype_field_add": _doctype_field_add,
    "doctype_field_remove": _doctype_field_remove,
    "fieldgroup_delete": _fieldgroup_delete,
    "condition_delete": _condition_delete,
    "reorder_fields": _reorder_fields,
    "move_field": _move_field,
}


@pytest.mark.parametrize("write", WRITES.values(), ids=WRITES.keys())
def test_valid_config_write_takes_effect_only_inside_the_sudo_window(
    client,
    admin_user,
    facility,
    doc_type_contact,
    field_template,
    doc_type_field,
    field_group,
    field_condition,
    settings,
    write,
):
    settings.SUDO_MODE_ENABLED = True
    url, data, observe, initial = write(
        facility=facility,
        doc_type_contact=doc_type_contact,
        field_template=field_template,
        doc_type_field=doc_type_field,
        field_group=field_group,
        field_condition=field_condition,
    )
    client.force_login(admin_user)
    assert observe() is initial

    _assert_sudo_bounce(client.post(url, data), htmx=False)
    _assert_sudo_bounce(client.post(url, data, HTTP_HX_REQUEST="true"), htmx=True)
    assert observe() is initial

    _grant_sudo(client)
    response = client.post(url, data, HTTP_HX_REQUEST="true")
    assert response.status_code in (200, 302), response.status_code
    assert observe() is not initial
