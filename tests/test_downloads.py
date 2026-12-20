from collections import Counter

import pytest

from conftest import USERS


NATIVE_BYTES = b"\x00\xffnative CAD payload\r\n"
ENGINEER_HEADERS = {"Tailscale-User-Login": USERS[0][0]}


@pytest.fixture(scope="module")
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
    key = created.json()["key"]

    checked_in = client.post(
        f"/parts/{key}/checkin",
        headers=ENGINEER_HEADERS,
        files={"native": ("bracket.SLDPRT", NATIVE_BYTES, "application/octet-stream")},
    )
    assert checked_in.status_code == 200, checked_in.text
    assert checked_in.json() == {"version": 1, "file_name": f"{key}_Download-bracket"}
    return key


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

    assert registrations["GET", "/parts/{key}/versions/{v}/{which}"] == 1
    assert {route: count for route, count in registrations.items() if count > 1} == {}


def test_organization_uses_persisted_names_and_preserves_part_response(client, checked_in_part):
    from sqlmodel import Session

    from db import engine
    from models import Part, Project, Subassembly

    with Session(engine) as session:
        session.add(Project(code="CUSTOM", name="Custom Project"))
        session.flush()
        session.add(Subassembly(project_code="CUSTOM", name="Custom group", folder_slug="Stored-folder"))
        part = session.get(Part, checked_in_part)
        part.description = "Updated description"
        session.commit()

    projects = client.get("/projects", headers=ENGINEER_HEADERS).json()
    assert projects["GB4"] == ["Pan base", "Tilt mechanism", "Laser mount"]
    assert projects["CUSTOM"] == ["Custom group"]
    created = client.post(
        "/parts", headers=ENGINEER_HEADERS,
        json={
            "project": "CUSTOM", "category": "MEC", "subassembly": "Custom group",
            "kind": "assembly", "description": "Fixture ++ frame",
        },
    )
    assert created.status_code == 201, created.text
    assert created.json() == {
        "key": "CUSTOM-MEC-0001",
        "folder": "CUSTOM/Stored-folder",
        "latest_version": None,
    }
    expected_fields = {"key", "category", "name", "project", "subassembly", "kind", "description", "created_by", "created_at"}
    detail = client.get(f"/parts/{checked_in_part}", headers=ENGINEER_HEADERS)
    assert set(detail.json()["part"]) == expected_fields
    assert detail.json()["part"]["name"] == "Download-bracket"
    search = client.get("/parts", headers=ENGINEER_HEADERS, params={"q": checked_in_part})
    assert set(search.json()[0]) == expected_fields
    download = client.get(f"/parts/{checked_in_part}/versions/1/native", headers=ENGINEER_HEADERS)
    assert download.headers["content-disposition"] == (
        f'attachment; filename="{checked_in_part}_Download-bracket.SLDPRT"'
    )


def test_persisted_description_key_keeps_existing_attachment_names(client):
    from sqlmodel import Session

    from db import engine
    from models import Lock, Part

    key = "GB4-MEC_Existing-bracket"
    with Session(engine) as session:
        session.add(Part(
            number=key, project="GB4", category="MEC", subassembly="Pan base",
            kind="part", description="Existing bracket", file_stem=key, created_by=USERS[0][0],
        ))
        session.flush()
        session.add(Lock(part_number=key, holder=USERS[0][0]))
        session.commit()

    for version in (1, 2):
        content = f"existing bracket version {version}".encode()
        stem = f"GB4-MEC-{version:04d}_Existing-bracket"
        checked_in = client.post(f"/parts/{key}/checkin", headers=ENGINEER_HEADERS,
                                 files={"native": ("existing.SLDPRT", content)})
        assert checked_in.status_code == 200, checked_in.text
        assert checked_in.json() == {"version": version, "file_name": stem}
        download = client.get(f"/parts/{key}/versions/{version}/native", headers=ENGINEER_HEADERS)
        assert download.status_code == 200
        assert download.content == content
        assert download.headers["content-disposition"] == f'attachment; filename="{stem}.SLDPRT"'
        if version == 1:
            assert client.post(f"/parts/{key}/checkout", headers=ENGINEER_HEADERS).status_code == 200
