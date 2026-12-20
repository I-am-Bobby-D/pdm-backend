from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest

from conftest import USERS
from test_org_api import provision


IDENTITY = "Tailscale-User-Login"
EDITOR = {IDENTITY: USERS[0][0]}
VIEWER = {IDENTITY: USERS[2][0]}
ADMIN_LOGIN = "org-api-admin@example.invalid"
FOLDERS_PROJECT = "ADMIN-FOLDERS"
FOLDERS_PATH = f"/projects/{FOLDERS_PROJECT}/subassemblies"


@pytest.fixture(scope="module")
def admin_headers(client):
    from sqlmodel import Session

    from db import engine
    from models import Project, Subassembly, User

    with Session(engine) as session:
        session.add(User(login=ADMIN_LOGIN, name="Organization Test Admin", role="engineer", is_admin=True))
        session.add(Project(code=FOLDERS_PROJECT, name="Organization Test Folders"))
        session.flush()
        session.add(Subassembly(project_code=FOLDERS_PROJECT, name="Pan base", folder_slug="Pan-base"))
        session.commit()
    try:
        yield {IDENTITY: ADMIN_LOGIN}
    finally:
        with Session(engine) as session:
            session.delete(session.get(User, ADMIN_LOGIN))
            session.commit()


@pytest.mark.parametrize(("path", "body", "expected"), [
    ("/projects", {"code": "ADMIN-AUTH", "name": "Authorized project"},
     {"code": "ADMIN-AUTH", "name": "Authorized project"}),
    ("/categories", {"code": "ADMINAUTH", "name": "Authorized category"},
     {"code": "ADMINAUTH", "name": "Authorized category"}),
    (FOLDERS_PATH, {"name": "Authorized folder"},
     {"project_code": FOLDERS_PROJECT, "name": "Authorized folder", "folder_slug": "Authorized-folder"}),
])
def test_admin_can_create_after_unauthorized_requests_are_rejected(client, admin_headers, path, body, expected):
    assert client.post(path, json=body).status_code == 401
    unknown = client.post(path, headers={IDENTITY: "unknown-admin@example.invalid"}, json=body)
    assert unknown.status_code == 403
    assert "not a registered user" in unknown.json()["detail"]
    for login, _, _ in USERS:
        response = client.post(path, headers={IDENTITY: login}, json=body)
        assert response.status_code == 403
    response = client.post(path, headers={**EDITOR, "Is-Admin": "true"}, json={**body, "is_admin": True})
    assert response.status_code == 403

    response = client.post(path, headers=admin_headers, json=body)
    assert response.status_code == 201, response.text
    assert response.json() == expected
    assert client.post(path, headers=admin_headers, json=body).status_code == 409


@pytest.mark.parametrize(("path", "body"), [
    ("/projects", {"code": "../Bad", "name": "Unsafe project"}),
    ("/projects", {"code": "CON", "name": "Reserved Windows folder"}),
    ("/projects", {"code": "REJECT-EXTRA", "name": "Extra field", "is_admin": True}),
    ("/projects", {"code": "REJECT-SPACE", "name": " Surrounding space "}),
    ("/projects", {"code": 123, "name": "Numeric code"}),
    ("/categories", {"code": "BAD-CODE", "name": "Hyphenated category"}),
    ("/categories", {"code": "REJECTCONTROL", "name": "Category\nname"}),
    ("/categories", {"code": "REJECTEXTRA", "name": "Extra field", "project_code": "GB4"}),
    ("/categories", {"code": "REJECTMISSING"}),
    (FOLDERS_PATH, {"name": "Casing", "folder_slug": "supplied"}),
    (FOLDERS_PATH, {"name": "../Escape"}),
    (FOLDERS_PATH, {"name": "NUL"}),
    (FOLDERS_PATH, {"name": "!!!"}),
    (FOLDERS_PATH, {"name": 123}),
])
def test_org_admin_rejects_malformed_and_unsafe_input(client, admin_headers, path, body):
    response = client.post(path, headers=admin_headers, json=body)
    assert response.status_code == 422, response.text


def test_org_admin_subassembly_requires_parent_and_rejects_slug_collisions(client, admin_headers):
    missing = client.post("/projects/ADMIN-MISSING/subassemblies", headers=admin_headers, json={"name": "Mount"})
    assert missing.status_code == 404
    response = client.post(FOLDERS_PATH, headers=admin_headers, json={"name": "pan-base"})
    assert response.status_code == 409


def test_org_admin_interoperates_with_cli_and_preserves_read_contracts(client, admin_headers, test_env):
    from db import engine

    def cad_state():
        with engine.connect() as conn:
            return tuple(conn.exec_driver_sql(f"SELECT * FROM {table} ORDER BY 1").all()
                         for table in ("counter", "part", "lock"))

    before = cad_state()
    vault = Path(test_env["VAULT_DIR"])
    vault_before = sorted(vault.rglob("*"))
    project = {"code": "ADMIN-READ", "name": "HTTP project"}
    created = client.post("/projects", headers=admin_headers, json=project)
    assert created.status_code == 201, created.text
    assert created.json() == project
    assert client.get("/projects", headers=VIEWER).json()["ADMIN-READ"] == []

    for args in (("project", "ADMIN-CLI", "CLI project"),
                 ("category", "AADMINCLI", "CLI category"),
                 ("subassembly", "ADMIN-READ", "Zulu mounts")):
        result = provision(test_env, *args)
        assert result.returncode == 0, result.stderr
    for path in ("/projects/ADMIN-READ/subassemblies", "/projects/ADMIN-CLI/subassemblies"):
        response = client.post(path, headers=admin_headers, json={"name": "Alpha mounts"})
        assert response.status_code == 201, response.text
        assert response.json()["folder_slug"] == "Alpha-mounts"

    category = {"code": "ZADMINHTTP", "name": "HTTP category"}
    response = client.post("/categories", headers=admin_headers, json=category)
    assert response.status_code == 201, response.text
    assert response.json() == category
    duplicate = provision(test_env, "category", category["code"], "Duplicate CLI category")
    assert duplicate.returncode != 0
    assert "already exists" in duplicate.stderr

    projects = client.get("/projects", headers=VIEWER).json()
    assert projects["ADMIN-READ"] == ["Zulu mounts", "Alpha mounts"]
    assert projects["ADMIN-CLI"] == ["Alpha mounts"]
    categories = client.get("/categories", headers=VIEWER).json()
    assert all(set(entry) == {"code", "name"} for entry in categories)
    assert {"code": "AADMINCLI", "name": "CLI category"} in categories
    assert category in categories
    assert [entry["code"] for entry in categories] == sorted(entry["code"] for entry in categories)
    assert cad_state() == before
    assert sorted(vault.rglob("*")) == vault_before


@pytest.mark.parametrize(("path", "body"), [
    ("/projects", {"code": "ADMIN-RACE", "name": "Concurrent project"}),
    ("/categories", {"code": "ADMINRACE", "name": "Concurrent category"}),
    (FOLDERS_PATH, {"name": "Concurrent folder"}),
])
def test_simultaneous_org_admin_duplicates_have_one_winner(client, admin_headers, path, body):
    ready = Barrier(2, timeout=10)

    def post():
        ready.wait()
        return client.post(path, headers=admin_headers, json=body)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = (pool.submit(post) for _ in range(2))
        assert sorted((first.result().status_code, second.result().status_code)) == [201, 409]


def test_org_admin_database_contention_is_retryable(client, admin_headers):
    from db import engine

    requests = (
        ("/projects", {"code": "ADMIN-BUSY", "name": "Busy project"}),
        ("/categories", {"code": "ADMINBUSY", "name": "Busy category"}),
        (FOLDERS_PATH, {"name": "Busy folder"}),
    )

    def post(request):
        path, body = request
        return client.post(path, headers=admin_headers, json=body)

    with engine.connect() as writer:
        writer.exec_driver_sql("BEGIN IMMEDIATE")
        with ThreadPoolExecutor(max_workers=3) as pool:
            responses = list(pool.map(post, requests))

    for response in responses:
        assert response.status_code == 503, response.text
        assert response.headers["Retry-After"] == "1"
    assert [post(request).status_code for request in requests] == [201, 201, 201]


def test_org_admin_translates_database_duplicate_but_rolls_back_unrelated_failure(client, admin_headers):
    from sqlalchemy import event
    from sqlalchemy.exc import IntegrityError
    from sqlmodel import Session

    from db import engine
    from models import Category, Project

    def force_project_primary_key_collision(session, flush_context, instances):
        for row in session.new:
            if isinstance(row, Project) and row.code == "ADMIN-CONSTRAINT":
                row.code = "GB4"

    event.listen(Session, "before_flush", force_project_primary_key_collision)
    request = {"code": "ADMIN-CONSTRAINT", "name": "Database duplicate"}
    try:
        assert client.post("/projects", headers=admin_headers, json=request).status_code == 409
    finally:
        event.remove(Session, "before_flush", force_project_primary_key_collision)

    with engine.begin() as conn:
        conn.exec_driver_sql("""
            CREATE TRIGGER test_org_admin_unrelated_failure BEFORE INSERT ON project
            WHEN NEW.code = 'ADMIN-CONSTRAINT'
            BEGIN
                INSERT INTO category (code, name) VALUES ('ADMINSIDEEFFECT', 'Side effect');
                INSERT INTO category (code, name) VALUES ('MEC', 'Colliding category');
            END
        """)
    try:
        with pytest.raises(IntegrityError, match=r"UNIQUE constraint failed: category\.code"):
            client.post("/projects", headers=admin_headers, json=request)
        with Session(engine) as session:
            assert session.get(Project, request["code"]) is None
            assert session.get(Category, "ADMINSIDEEFFECT") is None
    finally:
        with engine.begin() as conn:
            conn.exec_driver_sql("DROP TRIGGER test_org_admin_unrelated_failure")
    assert client.post("/projects", headers=admin_headers, json=request).status_code == 201
