from collections import Counter

import pytest

from conftest import USERS


NATIVE_BYTES = b"\x00\xffnative CAD payload\r\n"
ENGINEER_HEADERS = {"Tailscale-User-Login": USERS[0][0]}


@pytest.fixture
def checked_in_part(client):
    created = client.post(
        "/parts",
        headers=ENGINEER_HEADERS,
        json={
            "project": "GB4",
            "category": "MEC",
            "subassembly": "Pan base",
            "kind": "part",
            "description": "Download bracket",
        },
    )
    assert created.status_code == 201, created.text
    number = created.json()["number"]

    checked_in = client.post(
        f"/parts/{number}/checkin",
        headers=ENGINEER_HEADERS,
        files={"native": ("bracket.SLDPRT", NATIVE_BYTES, "application/octet-stream")},
    )
    assert checked_in.status_code == 200, checked_in.text
    assert checked_in.json() == {"version": 1}
    return number


def test_native_download_returns_uploaded_bytes(client, checked_in_part):
    response = client.get(
        f"/parts/{checked_in_part}/versions/1/native", headers=ENGINEER_HEADERS
    )

    assert response.status_code == 200
    assert response.content == NATIVE_BYTES
    assert response.headers["content-disposition"] == (
        f'attachment; filename="{checked_in_part}_Download-bracket.SLDPRT"'
    )


def test_download_rejects_unknown_version(client, checked_in_part):
    response = client.get(
        f"/parts/{checked_in_part}/versions/2/native", headers=ENGINEER_HEADERS
    )

    assert response.status_code == 404
    assert response.json() == {"detail": "No such part or version"}


def test_download_rejects_unavailable_step_file(client, checked_in_part):
    response = client.get(
        f"/parts/{checked_in_part}/versions/1/step", headers=ENGINEER_HEADERS
    )

    assert response.status_code == 404
    assert response.json() == {"detail": "No such file"}


def test_http_routes_are_registered_once(client):
    registrations = Counter(
        (method, route.path)
        for route in client.app.routes
        for method in getattr(route, "methods", ())
    )

    assert registrations["GET", "/parts/{number}/versions/{v}/{which}"] == 1
    assert {route: count for route, count in registrations.items() if count > 1} == {}
