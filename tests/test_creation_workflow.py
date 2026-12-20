import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path


ADMIN_LOGIN = "workflow-admin@example.invalid"
ENGINEER_LOGIN = "workflow-engineer@example.invalid"
VIEWER_LOGIN = "workflow-viewer@example.invalid"
ADMIN = {"Tailscale-User-Login": ADMIN_LOGIN}
ENGINEER = {"Tailscale-User-Login": ENGINEER_LOGIN}
VIEWER = {"Tailscale-User-Login": VIEWER_LOGIN}

CHILD = "LAB-7-FIX-0001"
ASSEMBLY = "LAB-7-FIX-0002"
CHILD_FILES = {"native": (".SLDPRT", b"\x00child native\r\n"), "step": (".step", b"child STEP\n")}
ASSEMBLY_FILES = {"native": (".SLDASM", b"\xffassembly native\r\n"), "step": (".step", b"assembly STEP\n")}
BOM = [{"child": CHILD, "version": 1, "quantity": 2}]


def _allocation_state(path):
    with closing(sqlite3.connect(path)) as connection:
        return tuple(
            connection.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()
            for table in ("counter", "part", "lock")
        )


def _create_workflow(client, path):
    project = {"code": "LAB-7", "name": "Test stand"}
    category = {"code": "FIX", "name": "Fixtures"}
    subassembly = {"name": "Sensor mounts"}
    for route, body, expected in (
        ("/projects", project, project),
        ("/projects/LAB-7/subassemblies", subassembly,
         {**subassembly, "project_code": "LAB-7", "folder_slug": "Sensor-mounts"}),
        ("/categories", category, category),
    ):
        response = client.post(route, headers=ADMIN, json=body)
        assert response.status_code == 201, response.text
        assert response.json() == expected

    projects = client.get("/projects", headers=ENGINEER)
    assert projects.status_code == 200, projects.text
    assert projects.json()["LAB-7"] == ["Sensor mounts"]
    categories = client.get("/categories", headers=ENGINEER)
    assert categories.status_code == 200, categories.text
    assert category in categories.json()

    part = {"project": "LAB-7", "subassembly": "Sensor mounts", "category": "FIX",
            "kind": "part", "description": "Sensor mount"}
    before = _allocation_state(path)
    blocked = client.post("/parts", headers=VIEWER, json=part)
    assert blocked.status_code == 403, blocked.text
    assert _allocation_state(path) == before

    for changes, detail in (
        ({"project": "MISSING"}, "Unknown project"),
        ({"subassembly": "Missing"}, "Unknown subassembly"),
        ({"subassembly": "Pan base"}, "Unknown subassembly"),
        ({"category": "MISSING"}, "Unknown category"),
        ({"kind": "fixture"}, "Unknown kind"),
    ):
        rejected = client.post("/parts", headers=ENGINEER, json={**part, **changes})
        assert rejected.status_code == 400, rejected.text
        assert rejected.json() == {"detail": detail}
        assert _allocation_state(path) == before
    missing_subassembly = {key: value for key, value in part.items() if key != "subassembly"}
    rejected = client.post("/parts", headers=ENGINEER, json=missing_subassembly)
    assert rejected.status_code == 422, rejected.text
    assert _allocation_state(path) == before

    for request, key, folder in (
        (part, CHILD, "LAB-7/Sensor-mounts"),
        ({**part, "kind": "assembly"}, ASSEMBLY, "LAB-7/Sensor-mounts"),
        ({**part, "project": "GB4", "subassembly": "Pan base"}, "GB4-FIX-0001", "GB4/Pan-base"),
        ({**part, "category": "ASM"}, "LAB-7-ASM-0001", "LAB-7/Sensor-mounts"),
    ):
        created = client.post("/parts", headers=ENGINEER, json=request)
        assert created.status_code == 201, created.text
        assert created.json() == {"key": key, "folder": folder, "latest_version": None}, created.text
        detail = client.get(f"/parts/{key}", headers=VIEWER)
        assert detail.status_code == 200, detail.text
        assert detail.json()["locked_by"] == ENGINEER_LOGIN
        assert detail.json()["part"]["kind"] == request["kind"]

    for key, files, fields in (
        (CHILD, CHILD_FILES, {}),
        (ASSEMBLY, ASSEMBLY_FILES, {"version": "1", "children": json.dumps(BOM)}),
    ):
        checked_in = client.post(f"/parts/{key}/checkin", headers=ENGINEER, data=fields, files={
            name: (f"uploaded{extension}", content) for name, (extension, content) in files.items()
        })
        assert checked_in.status_code == 200, checked_in.text
        assert checked_in.json() == {"version": 1, "file_name": f"{key}_Sensor-mount"}


def _verify_workflow(client, path):
    with closing(sqlite3.connect(path)) as connection:
        stems = connection.execute(
            "SELECT number, file_stem FROM part WHERE number IN (?, ?) ORDER BY number",
            (CHILD, ASSEMBLY),
        ).fetchall()
    assert stems == [(CHILD, f"{CHILD}_Sensor-mount"), (ASSEMBLY, f"{ASSEMBLY}_Sensor-mount")]

    children = client.get(f"/parts/{ASSEMBLY}/versions/1/children", headers=VIEWER)
    assert children.status_code == 200, children.text
    assert children.json() == BOM
    where_used = client.get(f"/parts/{CHILD}/where-used", headers=VIEWER)
    assert where_used.status_code == 200, where_used.text
    assert where_used.json() == [
        {"assembly": ASSEMBLY, "assembly_version": 1, "child_version": 1, "quantity": 2}
    ]

    for key, files in ((CHILD, CHILD_FILES), (ASSEMBLY, ASSEMBLY_FILES)):
        detail = client.get(f"/parts/{key}", headers=VIEWER)
        assert detail.status_code == 200, detail.text
        assert detail.json()["locked_by"] is None
        assert detail.json()["latest_version"] == 1
        history = client.get(f"/parts/{key}/versions", headers=VIEWER)
        assert history.status_code == 200, history.text
        assert [(row["part_key"], row["number"], row["author"]) for row in history.json()] == [
            (key, 1, ENGINEER_LOGIN)
        ]
        for which, (extension, content) in files.items():
            download = client.get(f"/parts/{key}/versions/1/{which}", headers=VIEWER)
            assert download.status_code == 200, download.text
            assert download.content == content
            assert download.headers["content-disposition"] == (
                f'attachment; filename="{key}_Sensor-mount{extension}"'
            )


def _run_workflow_phase(phase, db_path):
    from fastapi.testclient import TestClient

    from main import app

    with TestClient(app) as client:
        if phase == "create":
            _create_workflow(client, db_path)
        _verify_workflow(client, db_path)


def test_numbered_creation_workflow_survives_restart(migrated_db, testclient_socket):
    path, env = migrated_db
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.executemany(
            "INSERT INTO user (login, name, role, is_admin) VALUES (?, ?, ?, ?)",
            (
                (ADMIN_LOGIN, "Workflow Admin", "engineer", True),
                (ENGINEER_LOGIN, "Workflow Engineer", "engineer", False),
                (VIEWER_LOGIN, "Workflow Viewer", "viewer", False),
            ),
        )

    test_file = Path(__file__).resolve()
    script = """
import sys
from runpy import run_path

run_path(sys.argv[1])["_run_workflow_phase"](*sys.argv[2:])
"""
    for phase in ("create", "restart"):
        result = subprocess.run(
            [sys.executable, "-c", script, str(test_file), phase, str(path)],
            cwd=test_file.parents[1], env=env, capture_output=True, text=True, timeout=30,
        )
        assert result.returncode == 0, f"{phase} phase failed:\n{result.stdout}{result.stderr}"
