import hashlib
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from tempfile import mkdtemp

import pytest

from conftest import REPO_ROOT, alembic


@pytest.fixture
def legacy(test_env):
    root = Path(test_env["VAULT_DIR"]).parent
    scratch = Path(mkdtemp(prefix="legacy-", dir=root))
    path = scratch / "pdm.db"
    vault = scratch / "vault"
    vault.mkdir()
    env = {**test_env, "DB_URL": f"sqlite:///{path}", "VAULT_DIR": str(vault)}
    alembic(env, "upgrade", "0001_initial")
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
            INSERT INTO user VALUES ('migration@example.invalid', 'Engineer', 'engineer');
            INSERT INTO part VALUES
              ('GB4-MEC-0009', 'GB4', 'Pan base', 'assembly', 'Legacy  bracket!', 'migration@example.invalid', '2025-01-01'),
              ('LONG-PROJ-PUR-10000', 'LONG-PROJ', 'Optics & mounts', 'part', '!!!', 'migration@example.invalid', '2025-01-02'),
              ('LONG-PROJ-ELE-0002', 'LONG-PROJ', 'Optics & mounts', 'part', 'Cable', 'migration@example.invalid', '2025-01-02');
            INSERT INTO counter VALUES ('GB4-MEC', 3), ('LONG-PROJ-PUR', 10020), ('unused', 11);
            INSERT INTO lock VALUES ('LONG-PROJ-PUR-10000', 'migration@example.invalid', '2025-01-04');
            INSERT INTO bomlink VALUES ('GB4-MEC-0009', 'LONG-PROJ-PUR-10000', 3);
        """)
        for version, native, step in ((1, b"historical native", b"historical step"),
                                      (2, b"updated native", None)):
            hashes = []
            for content in (native, step):
                digest = hashlib.sha256(content).hexdigest() if content is not None else None
                if digest is not None:
                    target = vault / "objects" / digest[:2] / digest
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(content)
                hashes.append(digest)
            db.execute(
                "INSERT INTO version VALUES (?, 'GB4-MEC-0009', ?, ?, ?, ?, "
                "'migration@example.invalid', '2025-01-03')",
                (version, version, *hashes, f"Version {version}"),
            )
        db.commit()
        yield db, env


def test_organization_backfills_and_preserves_legacy_data(legacy):
    db, env = legacy
    part_fields = "number, project, subassembly, kind, description, created_by, created_at"
    original_parts = db.execute(f"SELECT {part_fields} FROM part ORDER BY number").fetchall()
    tables = ("user", "version", "lock", "bomlink")
    original_records = {table: db.execute(f"SELECT * FROM {table}").fetchall() for table in tables}

    alembic(env, "upgrade", "0002_organization")
    assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    assert db.execute(f"SELECT {part_fields} FROM part ORDER BY number").fetchall() == original_parts
    for table in tables:
        assert db.execute(f"SELECT * FROM {table}").fetchall() == original_records[table]
    assert db.execute("SELECT number, category, file_stem FROM part ORDER BY number").fetchall() == [
        ("GB4-MEC-0009", "MEC", "GB4-MEC-0009_Legacy-bracket"),
        ("LONG-PROJ-ELE-0002", "ELE", "LONG-PROJ-ELE-0002_Cable"),
        ("LONG-PROJ-PUR-10000", "PUR", "LONG-PROJ-PUR-10000_"),
    ]
    assert dict(db.execute("SELECT prefix, next_value FROM counter")) == {
        "GB4-MEC": 10, "LONG-PROJ-ELE": 3, "LONG-PROJ-PUR": 10020, "unused": 11,
    }
    assert db.execute("""
        SELECT number, file_stem, project || '/' || folder_slug
        FROM part JOIN subassembly ON (project, subassembly) = (project_code, name)
        ORDER BY number
    """).fetchall() == [
        ("GB4-MEC-0009", "GB4-MEC-0009_Legacy-bracket", "GB4/Pan-base"),
        ("LONG-PROJ-ELE-0002", "LONG-PROJ-ELE-0002_Cable", "LONG-PROJ/Optics-mounts"),
        ("LONG-PROJ-PUR-10000", "LONG-PROJ-PUR-10000_", "LONG-PROJ/Optics-mounts"),
    ]
    for native, step in db.execute("SELECT native_sha256, step_sha256 FROM version"):
        for digest in filter(None, (native, step)):
            obj = Path(env["VAULT_DIR"]) / "objects" / digest[:2] / digest
            assert hashlib.sha256(obj.read_bytes()).hexdigest() == digest

    assert db.execute(
        "SELECT folder_slug FROM subassembly WHERE project_code = 'LONG-PROJ'"
    ).fetchall() == [("Optics-mounts",)]
    db.execute("PRAGMA foreign_keys=ON")
    for statement in (
        "UPDATE project SET code = 'OTHER' WHERE code = 'GB4'",
        "UPDATE category SET code = 'OTHER' WHERE code = 'MEC'",
        "UPDATE part SET number = 'NEW' WHERE number = 'GB4-MEC-0009'",
        "UPDATE part SET file_stem = 'New' WHERE number = 'GB4-MEC-0009'",
        "UPDATE subassembly SET folder_slug = 'pan-base' WHERE name = 'Pan base'",
    ):
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            db.execute(statement)
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        db.execute("INSERT INTO subassembly VALUES ('GB4', 'Other', 'pan-base')")
    db.rollback()

    alembic(env, "downgrade", "0001_initial")
    assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    assert db.execute(f"SELECT {part_fields} FROM part ORDER BY number").fetchall() == original_parts
    for table in tables:
        assert db.execute(f"SELECT * FROM {table}").fetchall() == original_records[table]
    assert db.execute("SELECT next_value FROM counter WHERE prefix = 'GB4-MEC'").fetchone() == (10,)


@pytest.mark.parametrize(("sql", "diagnostic"), [
    ("UPDATE part SET number = 'LONG-PROJ-ELE-00002' WHERE number = 'LONG-PROJ-ELE-0002'", "noncanonical serial"),
    ("UPDATE part SET number = 'LONG-PROJ-UNK-0002' WHERE number = 'LONG-PROJ-ELE-0002'", "cannot parse number"),
    ("UPDATE part SET project = 'GB' WHERE number = 'GB4-MEC-0009'", "cannot parse number"),
    ("UPDATE part SET subassembly = 'pan BASE' WHERE number = 'GB4-MEC-0009'", "colliding folder slugs"),
    ("UPDATE part SET subassembly = '!!!' WHERE number = 'GB4-MEC-0009'", "empty legacy folder slug"),
    ("UPDATE lock SET holder = 'missing'", "foreign_key_check failed"),
])
def test_organization_preflight_leaves_legacy_data_untouched(legacy, sql, diagnostic):
    db, env = legacy
    db.execute(sql)
    db.commit()
    before = list(db.iterdump())
    result = alembic(env, "upgrade", "0002_organization", check=False)
    assert result.returncode != 0
    assert diagnostic in result.stderr
    assert list(db.iterdump()) == before


def test_bom_migration_preserves_unversioned_links_on_refusal(legacy):
    db, env = legacy
    alembic(env, "upgrade", "0002_organization")
    before = list(db.iterdump())
    result = alembic(env, "upgrade", "head", check=False)
    assert result.returncode != 0
    assert "requires an empty bomlink table" in result.stderr
    assert list(db.iterdump()) == before


def test_fresh_database_upgrade_seeds_original_catalog(migrated_db):
    path, env = migrated_db
    assert alembic(env, "current").stdout.strip() == "0004_user_admin (head)"
    alembic(env, "check")
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert db.execute("SELECT code FROM project").fetchall() == [("GB4",)]
        assert db.execute(
            "SELECT name, folder_slug FROM subassembly WHERE project_code = 'GB4' ORDER BY rowid"
        ).fetchall() == [
            ("Pan base", "Pan-base"), ("Tilt mechanism", "Tilt-mechanism"),
            ("Laser mount", "Laser-mount"),
        ]
        assert dict(db.execute("SELECT code, name FROM category")) == {
            "ASM": "Assembly", "ELE": "Electrical", "MEC": "Mechanical", "PUR": "Purchased",
        }
        assert db.execute("SELECT COUNT(*) FROM part").fetchone() == (0,)


def test_empty_bom_migration_round_trips(migrated_db):
    path, env = migrated_db
    with closing(sqlite3.connect(path)) as db:
        alembic(env, "downgrade", "0002_organization")
        assert [column[1] for column in db.execute("PRAGMA table_info(bomlink)")] == ["parent", "child", "quantity"]
        alembic(env, "upgrade", "head")
        alembic(env, "check")
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_part_configuration_foreign_keys(migrated_db):
    path, _ = migrated_db
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        with db:
            db.execute("INSERT INTO project VALUES ('OTHER', 'Other')")
            db.execute("INSERT INTO user (login, name, role) VALUES ('migration@example.invalid', 'Engineer', 'engineer')")
        sql = """
            INSERT INTO part (number, project, subassembly, kind, description, created_by,
                              created_at, category, file_stem)
            VALUES ('TEST', ?, 'Pan base', 'part', 'Test', 'migration@example.invalid',
                    '2025-01-01', ?, 'TEST_Test')
        """
        for project, category in (("OTHER", "MEC"), ("GB4", "MISSING")):
            with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"), db:
                db.execute(sql, (project, category))
        assert db.execute("SELECT COUNT(*) FROM part").fetchone() == (0,)


def test_versioned_bom_and_naming_survive_application_restart(migrated_db, testclient_socket):
    path, env = migrated_db
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("INSERT INTO user (login, name, role) VALUES ('migration@example.invalid', 'Engineer', 'engineer')")
    script = """
import json
import sys
from fastapi.testclient import TestClient
from main import app

headers = {"Tailscale-User-Login": "migration@example.invalid"}
assembly = "GB4-ASM-0001"
child = "GB4-MEC-0001"
body = {"project": "GB4", "subassembly": "Pan base", "category": "MEC",
        "kind": "part", "description": "New + bracket"}
with TestClient(app, headers=headers) as client:
    if sys.argv[1] == "allocate":
        response = client.post("/parts", json=body)
        assert response.status_code == 201, response.text
        assert response.json()["key"] == child
        response = client.post("/parts", json={**body, "category": "ASM", "kind": "assembly", "description": "Frame"})
        assert response.status_code == 201, response.text
        assert response.json()["key"] == assembly
        response = client.post(f"/parts/{child}/checkin", files={"native": ("new.SLDPRT", b"new")})
        assert response.status_code == 200, response.text
        response = client.post(f"/parts/{assembly}/checkin", files={"native": ("frame.SLDASM", b"frame")},
                               data={"children": json.dumps([{"child": child, "version": 1, "quantity": 2}])})
        assert response.status_code == 200, response.text
    else:
        detail = client.get(f"/parts/{child}").json()
        assert detail["part"]["description"] == "Edited after first process"
        assert detail["part"]["key"] == child
        download = client.get(f"/parts/{child}/versions/1/native")
        assert download.headers["content-disposition"] == 'attachment; filename="GB4-MEC-0001_New-bracket.SLDPRT"'
        assert download.content == b"new"
        response = client.post("/parts", json=body)
        assert response.status_code == 201, response.text
        assert response.json()["key"] == "GB4-MEC-0002"
        assert client.get(f"/parts/{assembly}/versions/1/children").json() == [
            {"child": child, "version": 1, "quantity": 2}
        ]
        assert client.get(f"/parts/{child}/where-used").json() == [
            {"assembly": assembly, "assembly_version": 1, "child_version": 1, "quantity": 2}
        ]
"""
    for phase in ("allocate", "restart"):
        result = subprocess.run(
            [sys.executable, "-c", script, phase], cwd=REPO_ROOT, env=env,
            capture_output=True, text=True, timeout=30,
        )
        assert result.returncode == 0, result.stderr
        if phase == "allocate":
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("UPDATE part SET description = 'Edited after first process' WHERE number = 'GB4-MEC-0001'")
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT parent, parent_version, child, child_version, quantity FROM bomlink").fetchall() == [
            ("GB4-ASM-0001", 1, "GB4-MEC-0001", 1, 2),
        ]
        db.execute("PRAGMA foreign_keys=ON")
        for column in ("parent_version", "child_version"):
            with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"), db:
                db.execute(f"UPDATE bomlink SET {column} = 2")
