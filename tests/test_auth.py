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
