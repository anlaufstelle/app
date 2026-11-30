from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from django.template import Context
from django.urls import URLResolver, get_resolver, reverse

from core import modules, nav
from core.forms.facility_settings import FacilitySettingsForm
from core.models import AuditLog
from core.reporting.registry import backend_is_available
from core.services.system.settings import update_settings
from core.services.zeitstrom_filters import resolve_zeitstrom_state
from core.services.zeitstrom_watch import build_zeitstrom_page_scope, build_zeitstrom_watch_snapshot
from core.templatetags.nav_tags import nav_mobile_bottom, nav_quick_create
from core.views.mixins import FeatureRequiredMixin, feature_required
from tests.test_facility_settings_hub import _post_data

DEFAULT_MODULES = frozenset(key for key, module in modules.MODULES.items() if module.default)
# Modules that only add fields to routes of their parent module and own no route.
ROUTELESS_MODULES = frozenset({"time_budget"})


def test_module_required_decorator_declares_its_route_feature():
    @feature_required("handover")
    def endpoint(request):
        raise AssertionError("metadata inspection must not call the view")

    assert endpoint.required_feature == "handover"


def test_feature_protected_routes_cover_the_module_registry():
    def walk(patterns):
        for pattern in patterns:
            if isinstance(pattern, URLResolver):
                yield from walk(pattern.url_patterns)
            else:
                yield pattern

    seen = set()
    for pattern in walk(get_resolver().url_patterns):
        callback = pattern.callback
        view = getattr(callback, "view_class", None)
        mixin_key = view.required_feature if view and issubclass(view, FeatureRequiredMixin) else None
        for owner in (callback, getattr(view, "dispatch", None)):
            decorator_key = getattr(owner, "required_feature", None)
            if decorator_key is not None:
                assert decorator_key in modules.MODULES, pattern
                seen.add(decorator_key)
        if mixin_key is not None:
            assert mixin_key in modules.MODULES, pattern
            seen.add(mixin_key)

    assert not seen & ROUTELESS_MODULES
    assert seen == set(modules.MODULES) - ROUTELESS_MODULES, (
        f"Modules without guarded routes: {set(modules.MODULES) - ROUTELESS_MODULES - seen}"
    )


def test_effective_module_requires_every_ancestor(monkeypatch):
    handover = modules.MODULES["handover"]
    monkeypatch.setitem(modules.MODULES, "child", modules.FacilityModule("feature_child", "Child", "", "handover"))
    monkeypatch.setitem(modules.MODULES, "leaf", modules.FacilityModule("feature_leaf", "Leaf", "", "child"))

    default_modules = set(DEFAULT_MODULES)
    assert modules.active_modules(None) == default_modules | {"child", "leaf"}
    assert modules.active_modules(SimpleNamespace(**{handover.field: False})) == default_modules - {"handover"}
    assert modules.active_modules(SimpleNamespace(feature_child=False)) == default_modules
    assert modules.facility_features(None) == set()


def test_feature_is_additional_to_navigation_role_gate():
    entry = nav.NavItem("pilot", "Pilot", gates=("can_view",), feature="handover")

    assert nav.is_visible(entry, SimpleNamespace(can_view=True, facility_features={"handover"}))
    assert not nav.is_visible(entry, SimpleNamespace(can_view=False, facility_features={"handover"}))
    assert not nav.is_visible(entry, SimpleNamespace(can_view=True, facility_features=set()))


def test_bottom_bar_and_quick_create_filter_module_slots(monkeypatch):
    tasks = replace(nav.AUFGABEN, feature="handover")
    action, help_text = nav.QUICK_CREATE[2]
    monkeypatch.setattr(nav, "MOBILE_BOTTOM", (nav.ZEITSTROM, tasks))
    monkeypatch.setattr(nav, "QUICK_CREATE", ((replace(action, feature="handover"), help_text),))
    user = SimpleNamespace(is_assistant_or_above=True, is_staff_or_above=True, facility_features=set())
    context = Context({"user": user})

    assert [item.key for item in nav_mobile_bottom(context)["items"]] == ["zeitstrom"]
    assert not nav_quick_create(context, "mobile")
    user.facility_features = {"handover"}
    assert [item.key for item in nav_mobile_bottom(context)["items"]] == ["zeitstrom", "workitems"]
    assert [item.key for item, _ in nav_quick_create(context, "mobile")] == ["workitem"]


@pytest.mark.django_db
def test_user_module_flags_share_the_cached_settings_relation(staff_user, settings_obj, django_assert_num_queries):
    assert staff_user.facility.settings.pk == settings_obj.pk
    with django_assert_num_queries(0):
        assert staff_user.facility_features == DEFAULT_MODULES
        assert staff_user.facility_features is staff_user.facility_features


def test_report_backend_checks_required_module_before_its_own_availability():
    availability = Mock(return_value=True)
    backend = SimpleNamespace(required_module="handover", is_available=availability)
    facility = SimpleNamespace(settings=SimpleNamespace(feature_handover=False))

    assert not backend_is_available(backend, facility)
    availability.assert_not_called()
    facility.settings.feature_handover = True
    assert backend_is_available(backend, facility)
    availability.assert_called_once_with(facility)


@pytest.mark.django_db
def test_disabled_handover_hides_operational_surfaces(client, staff_user, settings_obj):
    client.force_login(staff_user)
    assert b'data-testid="nav-handover"' in client.get(reverse("core:zeitstrom")).content
    assert b'data-testid="dashboard-handover"' in client.get(reverse("core:dashboard")).content

    settings_obj.feature_handover = False
    settings_obj.save(update_fields=["feature_handover"])

    assert b'data-testid="nav-handover"' not in client.get(reverse("core:zeitstrom")).content
    assert b'data-testid="dashboard-handover"' not in client.get(reverse("core:dashboard")).content
    assert client.get(reverse("core:zeitstrom", query={"view": "uebergabe"})).url == reverse("core:zeitstrom")
    assert client.post(reverse("core:handover_note"), {}).status_code == 404
    assert client.get(reverse("core:handover_note")).status_code == 404
    assert client.get(reverse("core:handover")).status_code == 404
    contacts = client.get(reverse("core:zeitstrom")).context["kpis"]["contacts_url"]
    assert "date_from=" in contacts and "date_to=" in contacts


@pytest.mark.django_db
def test_disabled_handover_reloads_existing_watch_and_excludes_the_note(
    client, staff_user, facility, settings_obj, monkeypatch
):
    state = resolve_zeitstrom_state({"view": "uebergabe"}, facility)
    scope = build_zeitstrom_page_scope(staff_user, facility)
    client.force_login(staff_user)
    settings_obj.feature_handover = False
    settings_obj.save(update_fields=["feature_handover"])
    facility.refresh_from_db()
    projection = Mock()
    monkeypatch.setattr("core.services.zeitstrom_watch._handover_note_projection", projection)

    watch = client.get(
        reverse("core:zeitstrom_watch", query={"view": "uebergabe"}),
        headers={"X-Zeitstrom-Page-Scope": scope},
    )
    assert watch.status_code == 409
    assert build_zeitstrom_watch_snapshot(staff_user, facility, state).changed_components == ()
    projection.assert_not_called()


@pytest.mark.django_db
def test_offline_facility_bundle_refreshes_when_handover_is_disabled(client, staff_user, settings_obj):
    client.force_login(staff_user)
    url = reverse("core:offline_facility_bundle")
    before = client.get(url)
    assert before.json()["features"] == sorted(DEFAULT_MODULES)

    settings_obj.feature_handover = False
    settings_obj.save(update_fields=["feature_handover"])
    after = client.get(url, HTTP_IF_NONE_MATCH=before.headers["ETag"])

    assert after.status_code == 200
    assert after.json()["features"] == sorted(DEFAULT_MODULES - {"handover"})
    assert after.headers["ETag"] != before.headers["ETag"]


@pytest.mark.django_db
@pytest.mark.parametrize("module", modules.MODULES.values(), ids=lambda module: module.field)
def test_settings_exposes_switch_and_audits_actual_boolean(admin_user, settings_obj, module):
    assert module.field in FacilitySettingsForm(instance=settings_obj, facility=settings_obj.facility).fields
    assert getattr(settings_obj, module.field) is module.default
    update_settings(settings_obj, admin_user, **{module.field: not module.default})

    audit = AuditLog.objects.get(action=AuditLog.Action.SETTINGS_CHANGE)
    assert audit.detail["changes"][module.field] == {"old": module.default, "new": not module.default}


def test_time_budget_is_an_optional_case_module():
    budget = modules.MODULES["time_budget"]

    assert (budget.field, budget.parent, budget.default) == ("feature_time_budget", "cases", False)
    assert modules.module_ancestors("time_budget") == ("cases", "clients")
    assert "time_budget" not in modules.active_modules(None)
    switched_on = {module.field: True for module in modules.MODULES.values()}
    assert "time_budget" in modules.active_modules(SimpleNamespace(**switched_on))
    for parent in ("feature_cases", "feature_clients"):
        assert "time_budget" not in modules.active_modules(SimpleNamespace(**{**switched_on, parent: False}))


@pytest.mark.django_db
def test_time_budget_switch_sits_under_cases_in_the_settings_form(settings_obj):
    form = FacilitySettingsForm(instance=settings_obj, facility=settings_obj.facility)
    fields = list(form.fields)

    assert fields.index("feature_cases") < fields.index("feature_time_budget")
    assert "feature_time_budget" in form.module_child_fields
    assert form.fields["feature_time_budget"].widget.attrs["data-module-parents"] == "feature_cases feature_clients"
    assert form.initial["feature_time_budget"] is False


@pytest.mark.django_db
def test_settings_form_keeps_time_budget_when_cases_are_switched_off(settings_obj):
    settings_obj.feature_time_budget = True
    settings_obj.save(update_fields=["feature_time_budget"])
    data = _post_data(settings_obj)
    del data["feature_cases"], data["feature_time_budget"]
    bound = FacilitySettingsForm(data, instance=settings_obj, facility=settings_obj.facility)

    assert bound.is_valid(), bound.errors
    assert (bound.cleaned_data["feature_cases"], bound.cleaned_data["feature_time_budget"]) == (False, True)


@pytest.mark.django_db
def test_offline_facility_bundle_lists_time_budget_only_when_switched_on(client, staff_user, settings_obj):
    client.force_login(staff_user)
    url = reverse("core:offline_facility_bundle")
    assert "time_budget" not in client.get(url).json()["features"]

    settings_obj.feature_time_budget = True
    settings_obj.save(update_fields=["feature_time_budget"])
    assert "time_budget" in client.get(url).json()["features"]

    settings_obj.feature_cases = False
    settings_obj.save(update_fields=["feature_cases"])
    assert "time_budget" not in client.get(url).json()["features"]
