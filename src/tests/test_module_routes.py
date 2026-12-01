"""Every route of a facility module is closed while the module is off (Refs #2789, #2796).

The route-to-module table and its exceptions live next to the role expectations
in ``_authz_expectations.py``. The guard derives the module routes from the
active URL resolver, so a new endpoint of a module is requested here without a
further entry, and a route that forgets its module check fails.
"""

import pytest
from django.urls import URLResolver, get_resolver, reverse

from core import modules
from core.views.attachments import BaseAttachmentDownloadView
from core.views.mixins import ClientsOrLeadRequiredMixin, FeatureRequiredMixin
from tests._authz_expectations import (
    EXPECTATIONS,
    MODULE_ROUTE_EXCEPTIONS,
    MODULE_ROUTES,
    MUTATION_PROBE_DATA,
    ROLES,
    ROUTELESS_MODULES,
)
from tests._rbac_helpers import resolve_fixture_kwargs

FACILITY_ROLES = tuple(role for role in ROLES if role != "super_admin")
EXPECTATION_BY_NAME = {expectation.url_name: expectation for expectation in EXPECTATIONS}


def _route_names():
    def walk(patterns, namespace=""):
        for pattern in patterns:
            if isinstance(pattern, URLResolver):
                prefix = f"{pattern.namespace}:" if pattern.namespace else ""
                yield from walk(pattern.url_patterns, namespace + prefix)
            elif pattern.name:
                yield namespace + pattern.name, pattern.callback

    return dict(walk(get_resolver().url_patterns))


def modules_of(route):
    return {key for key, entries in MODULE_ROUTES.items() if any(route.startswith(entry) for entry in entries)}


def _module_cells():
    for route in sorted(_route_names()):
        for module in sorted(modules_of(route)):
            yield pytest.param(route, module, id=f"{route}-{module}")


def _declared_modules(callback):
    """Module checks a view declares in code (mixins, download base, decorator)."""
    view = getattr(callback, "view_class", None)
    declared = set()
    if view is not None and issubclass(view, FeatureRequiredMixin):
        declared.add(view.required_feature)
    if view is not None and issubclass(view, ClientsOrLeadRequiredMixin):
        declared.add("clients")
    if view is not None and issubclass(view, BaseAttachmentDownloadView):
        declared.add("file_vault")
    if getattr(callback, "required_feature", None):
        declared.add(callback.required_feature)
    return declared


def test_every_module_has_a_route_row_and_routes():
    assert set(MODULE_ROUTES) == set(modules.MODULES) - set(ROUTELESS_MODULES)
    routes = _route_names()
    for module, entries in MODULE_ROUTES.items():
        for entry in entries:
            assert any(route.startswith(entry) for route in routes), f"{module}: no route matches {entry}"


def test_routeless_modules_name_a_reason_and_an_ancestor_row():
    """A module without routes needs a reason and an ancestor whose row closes the routes it extends."""
    assert not set(ROUTELESS_MODULES) & set(MODULE_ROUTES)
    declared = {module for callback in _route_names().values() for module in _declared_modules(callback)}
    for module, reason in ROUTELESS_MODULES.items():
        assert module in modules.MODULES, module
        assert reason.strip(), module
        assert module not in declared, f"{module} guards a route, so it needs a route row"
        assert set(modules.module_ancestors(module)) & set(MODULE_ROUTES), module


def test_exceptions_name_module_routes_with_a_reason():
    routes = _route_names()
    for route, (roles, reason) in MODULE_ROUTE_EXCEPTIONS.items():
        assert route in routes, route
        assert modules_of(route), f"{route} is no module route"
        assert roles and reason.strip(), route


def test_declared_module_checks_are_in_the_table():
    """A view that checks a module in code must be requested by the guard for that module."""
    missing = []
    for route, callback in _route_names().items():
        for module in _declared_modules(callback):
            # A child module is only active with its ancestors, so a parent row covers it too.
            if not {module, *modules.module_ancestors(module)} & modules_of(route):
                missing.append(f"{route}: {module}")
    assert not missing, missing


def test_guard_notices_a_route_without_its_module_row(monkeypatch):
    """Self-test: a module route outside every row would not be requested."""
    monkeypatch.setitem(MODULE_ROUTES, "workitems", ("core:workitem_inbox",))
    assert "workitems" not in modules_of("core:workitem_detail")
    with pytest.raises(AssertionError):
        test_declared_module_checks_are_in_the_table()


@pytest.mark.django_db
@pytest.mark.parametrize("route,module", list(_module_cells()))
def test_module_route_is_closed_while_the_module_is_off(client, request, facility, route, module):
    from core.models import Settings

    expectation = EXPECTATION_BY_NAME[route]
    users = request.getfixturevalue("matrix_users")
    url = reverse(route, kwargs=resolve_fixture_kwargs(expectation.url_kwargs, request) or None)
    settings, _ = Settings.objects.get_or_create(facility=facility)
    field = modules.MODULES[module].field
    keeping, _reason = MODULE_ROUTE_EXCEPTIONS.get(route, (frozenset(), ""))

    setattr(settings, field, False)
    settings.save(update_fields=[field])
    for method, allowed in expectation.methods:
        data = MUTATION_PROBE_DATA.get(route, {}) if method == "POST" else {}
        for role in FACILITY_ROLES:
            if role not in allowed:
                continue
            client.force_login(users[role])
            status = getattr(client, method.lower())(url, data).status_code
            if role in keeping:
                opened = status not in (403, 404) or status in expectation.extra_ok
                assert opened and status < 500, f"{method} {url} as {role} while {module} is off: {status}"
            else:
                assert status == 404, f"{method} {url} as {role} while {module} is off: {status}"

    if keeping:
        return  # The roles keeping access were the positive control; their POST may have changed the record.
    # Positive control: the same request is open again with the module on.
    setattr(settings, field, True)
    settings.save(update_fields=[field])
    method, allowed = expectation.methods[0]
    role = next(role for role in FACILITY_ROLES if role in allowed)
    client.force_login(users[role])
    data = MUTATION_PROBE_DATA.get(route, {}) if method == "POST" else {}
    status = getattr(client, method.lower())(url, data).status_code
    assert status not in (403, 404) or status in expectation.extra_ok, f"{method} {url} as {role}: {status}"
