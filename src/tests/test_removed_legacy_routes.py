"""Former addresses are gone: no redirect, no file, just 404 (Refs #3030)."""

import pytest


@pytest.mark.django_db
@pytest.mark.parametrize(
    "path",
    [
        "/uebergabe/",
        "/aktivitaetslog/",
        "/timeline/",
        "/statistics/external/",
        "/statistics/external/?format=json",
        "/wissen/",
        "/wissen/redaktion/?status=draft",
        "/wissen/b5adcbcc-1700-4502-ac9c-b4be43d3a577/",
    ],
)
def test_former_address_is_not_found(client, lead_user, path):
    client.force_login(lead_user)

    assert client.get(path).status_code == 404


@pytest.mark.django_db
def test_former_knowledge_edit_address_does_not_forward_a_post(client, lead_user):
    client.force_login(lead_user)

    response = client.post("/wissen/b5adcbcc-1700-4502-ac9c-b4be43d3a577/bearbeiten/", {"action": "draft"})

    assert response.status_code == 404
