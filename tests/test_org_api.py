from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import subprocess
import sys

import pytest

from conftest import REPO_ROOT, USERS


ENGINEER = {"Tailscale-User-Login": USERS[0][0]}
VIEWER = {"Tailscale-User-Login": USERS[2][0]}


def provision(env, *args):
    return subprocess.run(
        [sys.executable, "provision_org.py", *args],
        cwd=REPO_ROOT, env=env, capture_output=True, text=True, timeout=15,
    )


def test_provisioned_catalog_and_part_validation(client, test_env):
    for args in (
        ("project", "TEST-ORG", "Test Organization"),
        ("project", "EMPTY", "Empty Project"),
        ("category", "FIX", "Fixtures"),
        ("subassembly", "TEST-ORG", "Sensor mounts"),
    ):
        result = provision(test_env, *args)
        assert result.returncode == 0, result.stderr

    assert client.get("/categories").status_code == 401
    response = client.get("/categories", headers=VIEWER)
    assert response.status_code == 200
    assert {"code": "FIX", "name": "Fixtures"} in response.json()
    assert [entry["code"] for entry in response.json()] == sorted(
        entry["code"] for entry in response.json()
    )
    assert all(set(entry) == {"code", "name"} for entry in response.json())
    projects = client.get("/projects", headers=VIEWER).json()
    assert projects["EMPTY"] == []
    assert projects["TEST-ORG"] == ["Sensor mounts"]

    from db import engine

    def allocation_state():
        with engine.connect() as conn:
            return tuple(
                conn.exec_driver_sql(f"SELECT * FROM {table} ORDER BY 1").all()
                for table in ("part", "counter", "lock")
            )

    before = allocation_state()
    body = {"project": "TEST-ORG", "subassembly": "Sensor mounts",
            "category": "FIX", "kind": "assembly", "description": "Mount!"}
    for change, detail in (
        ({"project": "MISSING"}, "Unknown project"),
        ({"project": "EMPTY"}, "Unknown subassembly"),
        ({"category": "MISSING"}, "Unknown category"),
        ({"kind": "fixture"}, "Unknown kind"),
        ({"description": ""}, "Description is required"),
        ({"description": " \t\n\u2003"}, "Description is required"),
        ({"description": " -- !!! -- "}, "Description must produce a nonempty slug"),
        ({"description": f"{'a' * 59} ! b"}, "Description slug must be at most 60 characters"),
    ):
        response = client.post("/parts", headers=ENGINEER, json={**body, **change})
        assert response.status_code == 400
        assert response.json() == {"detail": detail}
        assert allocation_state() == before

    response = client.post("/parts", headers=ENGINEER, json=body)
    assert response.status_code == 201, response.text
    assert response.json() == {
        "key": "TEST-ORG-FIX-0001",
        "folder": "TEST-ORG/Sensor-mounts",
        "latest_version": None,
    }
    duplicate = client.post("/parts", headers=ENGINEER, json=body)
    assert duplicate.status_code == 201, duplicate.text
    assert duplicate.json()["key"] == "TEST-ORG-FIX-0002"
    detail = client.get("/parts/TEST-ORG-FIX-0001", headers=VIEWER).json()
    assert detail["locked_by"] == USERS[0][0]
    checked_in = client.post(
        "/parts/TEST-ORG-FIX-0001/checkin", headers=ENGINEER,
        files={"native": ("input.SLDASM", b"assembly"), "step": ("input.step", b"step")},
    )
    assert checked_in.status_code == 200, checked_in.text
    for which, extension, content in (("native", ".SLDASM", b"assembly"), ("step", ".step", b"step")):
        download = client.get(f"/parts/TEST-ORG-FIX-0001/versions/1/{which}", headers=VIEWER)
        assert download.content == content
        assert download.headers["content-disposition"] == f'attachment; filename="TEST-ORG-FIX-0001_Mount{extension}"'


def test_description_slug_at_limit_is_used_for_create_and_download(client):
    from sqlmodel import Session

    from db import engine
    from models import Part

    description = f"  {'a' * 58} ... b !!!  "
    body = {"project": "GB4", "subassembly": "Pan base", "category": "MEC",
            "kind": "part", "description": description}
    created = client.post("/parts", headers=ENGINEER, json=body)
    assert created.status_code == 201, created.text
    key = created.json()["key"]
    stem = f"{key}_{'a' * 58}-b"
    assert created.json() == {"key": key, "folder": "GB4/Pan-base", "latest_version": None}
    with Session(engine) as session:
        part = session.get(Part, key)
        assert part.file_stem == stem
        assert part.description == description

    checked_in = client.post(
        f"/parts/{key}/checkin", headers=ENGINEER,
        files={"native": ("input.SLDPRT", b"part"), "step": ("input.step", b"step")},
    )
    assert checked_in.status_code == 200, checked_in.text
    for which, extension in (("native", ".SLDPRT"), ("step", ".step")):
        download = client.get(f"/parts/{key}/versions/1/{which}", headers=VIEWER)
        assert download.status_code == 200
        assert download.headers["content-disposition"] == f'attachment; filename="{stem}{extension}"'


@pytest.mark.parametrize(("args", "message"), [
    (("project", "../BAD", "Unsafe"), "uppercase ASCII"),
    (("project", "CON", "Reserved"), "usable folder name"),
    (("project", "GB4", "Duplicate"), "already exists"),
    (("category", "BAD-CODE", "Invalid"), "uppercase ASCII"),
    (("category", "MEC", "Duplicate"), "already exists"),
    (("subassembly", "MISSING", "Pan base"), "Unknown project"),
    (("subassembly", "GB4", "../Unsafe"), "path separators"),
    (("subassembly", "GB4", "!!!"), "usable folder name"),
    (("subassembly", "GB4", "Pan base"), "already exists"),
    (("subassembly", "GB4", "pan-base"), "collides with subassembly"),
])
def test_provision_rejects_invalid_or_duplicate_records(migrated_db, args, message):
    _, env = migrated_db
    result = provision(env, *args)
    assert result.returncode != 0
    assert message in result.stderr


def test_failed_creator_checkout_rolls_back_part_and_counter(client):
    from sqlalchemy import event
    from sqlalchemy.exc import IntegrityError
    from sqlmodel import Session

    from db import engine
    from models import Counter, Lock, Part

    body = {"project": "GB4", "subassembly": "Pan base", "category": "PUR",
            "kind": "part", "description": "Rollback test"}
    with Session(engine) as session:
        counter = session.get(Counter, "GB4-PUR")
        before = counter.next_value if counter else None
    key = f"GB4-PUR-{before or 1:04d}"

    def invalidate_checkout(session, flush_context, instances):
        for row in session.new:
            if isinstance(row, Lock) and row.part_number == key:
                row.holder = "missing@example.invalid"

    event.listen(Session, "before_flush", invalidate_checkout)
    try:
        with pytest.raises(IntegrityError, match="FOREIGN KEY"):
            client.post("/parts", headers=ENGINEER, json=body)
    finally:
        event.remove(Session, "before_flush", invalidate_checkout)

    with Session(engine) as session:
        counter = session.get(Counter, "GB4-PUR")
        assert (counter.next_value if counter else None) == before
        assert session.get(Part, key) is None
        assert session.get(Lock, key) is None
    response = client.post("/parts", headers=ENGINEER, json=body)
    assert response.status_code == 201, response.text
    assert response.json()["key"] == key


def test_same_subassembly_name_is_allowed_in_multiple_projects(migrated_db):
    _, env = migrated_db
    for args in (("project", "SISTER", "Sister project"), ("subassembly", "SISTER", "Pan base")):
        result = provision(env, *args)
        assert result.returncode == 0, result.stderr


def test_concurrent_same_descriptions_allocate_independent_prefixes(client):
    from sqlmodel import Session

    from db import engine
    from models import Counter, Project, Subassembly

    with Session(engine) as session:
        session.add_all(Project(code=code, name=code) for code in ("PARALLEL", "PARALLEL-OTHER"))
        session.flush()
        session.add_all(
            Subassembly(project_code=code, name="Pan base", folder_slug="Pan-base")
            for code in ("PARALLEL", "PARALLEL-OTHER")
        )
        session.commit()

    body = {"project": "PARALLEL", "subassembly": "Pan base", "category": "MEC",
            "kind": "part", "description": "Parallel test"}
    count = 6
    ready = Barrier(count, timeout=10)

    def create(_):
        ready.wait()
        return client.post("/parts", headers=ENGINEER, json=body)

    with ThreadPoolExecutor(max_workers=count) as pool:
        responses = list(pool.map(create, range(count)))
    assert [response.status_code for response in responses] == [201] * count
    keys = sorted(response.json()["key"] for response in responses)
    assert keys == [f"PARALLEL-MEC-{serial:04d}" for serial in range(1, count + 1)]
    key = keys[0]
    assert client.get(f"/parts/{key}", headers=ENGINEER).json()["locked_by"] == USERS[0][0]

    alternate = client.post("/parts", headers=ENGINEER, json={**body, "category": "ELE"})
    assert alternate.status_code == 201, alternate.text
    assert alternate.json()["key"] == "PARALLEL-ELE-0001"
    other_project = client.post("/parts", headers=ENGINEER, json={**body, "project": "PARALLEL-OTHER"})
    assert other_project.status_code == 201, other_project.text
    assert other_project.json()["key"] == "PARALLEL-OTHER-MEC-0001"
    with Session(engine) as session:
        assert session.get(Counter, "PARALLEL-MEC").next_value == count + 1
        assert session.get(Counter, "PARALLEL-ELE").next_value == 2
        assert session.get(Counter, "PARALLEL-OTHER-MEC").next_value == 2

    assert client.post(f"/parts/{key}/undo-checkout", headers=ENGINEER).status_code == 200
    newest = client.post("/parts", headers=ENGINEER, json=body)
    assert newest.status_code == 201, newest.text
    assert newest.json()["key"] == f"PARALLEL-MEC-{count + 1:04d}"
