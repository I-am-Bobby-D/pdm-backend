import subprocess
import sys

import pytest

from conftest import REPO_ROOT, USERS


@pytest.mark.parametrize(("login", "name", "role"), USERS)
def test_me_returns_registered_identity(client, login, name, role):
    response = client.get("/me", headers={"Tailscale-User-Login": login})

    assert response.status_code == 200
    assert response.json() == {"login": login, "name": name, "role": role}


def test_me_requires_identity(client):
    response = client.get("/me")

    assert response.status_code == 401
    assert response.json() == {"detail": "No Tailscale identity on this request"}


def test_me_rejects_unknown_identity(client):
    login = "unknown@example.invalid"
    response = client.get("/me", headers={"Tailscale-User-Login": login})

    assert response.status_code == 403
    assert response.json() == {"detail": f"{login} is not a registered user"}


def test_viewer_can_read_parts_but_cannot_create_them(client):
    headers = {"Tailscale-User-Login": "viewer@example.invalid"}
    assert client.get("/parts", headers=headers).status_code == 200

    response = client.post(
        "/parts",
        headers=headers,
        json={
            "project": "GB4",
            "category": "MEC",
            "subassembly": "Pan base",
            "kind": "part",
            "description": "Test bracket",
        },
    )

    assert response.status_code == 403
    assert response.json() == {"detail": "Role 'viewer' cannot do this"}


def test_production_rejects_dev_user(test_env):
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; sys.path.insert(0, sys.argv[1]); import main",
            str(REPO_ROOT),
        ],
        env={**test_env, "PDM_ENV": "production", "DEV_USER": USERS[0][0]},
        capture_output=True,
        text=True,
        timeout=15,
    )

    assert result.returncode == 1, result.stderr
    assert result.stderr.rstrip().endswith(
        "RuntimeError: DEV_USER cannot be enabled in production"
    ), result.stderr


def test_admin_dependency_uses_persisted_flag_without_changing_cad_roles(client):
    import sqlite3
    from contextlib import closing

    from fastapi import Depends, FastAPI
    from fastapi.testclient import TestClient

    from auth import require_admin
    from db import DB_URL

    probe = FastAPI()

    @probe.post("/admin")
    def admin_probe(user=Depends(require_admin)):
        return {"login": user.login}

    engineer, _, viewer, lead = USERS

    def headers(account):
        return {"Tailscale-User-Login": account[0]}

    with TestClient(probe) as admin_client:
        assert admin_client.post("/admin").status_code == 401
        response = admin_client.post("/admin", headers={"Tailscale-User-Login": "unknown@example.invalid"})
        assert response.status_code == 403
        assert "not a registered user" in response.json()["detail"]
        for account in (engineer, viewer, lead):
            assert admin_client.post("/admin", headers=headers(account)).status_code == 403
        forged = admin_client.post(
            "/admin", headers={**headers(lead), "Is-Admin": "true"},
            json={"is_admin": True, "login": viewer[0]},
        )
        assert forged.status_code == 403

        with closing(sqlite3.connect(DB_URL.removeprefix("sqlite:///"))) as db:
            try:
                with db:
                    db.execute("UPDATE user SET is_admin = 1 WHERE login = ?", (viewer[0],))
                response = admin_client.post("/admin", headers=headers(viewer))
                assert response.status_code == 200
                assert response.json() == {"login": viewer[0]}
                assert client.get("/me", headers=headers(viewer)).json() == {
                    "login": viewer[0], "name": viewer[1], "role": viewer[2],
                }
                response = client.post("/parts", headers=headers(viewer), json={
                    "project": "GB4", "category": "MEC", "subassembly": "Pan base",
                    "kind": "part", "description": "Admin viewer cannot create this part",
                })
                assert response.status_code == 403
                assert response.json() == {"detail": "Role 'viewer' cannot do this"}
            finally:
                with db:
                    db.execute("UPDATE user SET is_admin = 0 WHERE login = ?", (viewer[0],))
