import sqlite3
import subprocess
import sys
from contextlib import closing

import pytest

from conftest import REPO_ROOT, alembic


LOGIN = "admin-test@example.invalid"


def user_command(env, *args):
    return subprocess.run(
        [sys.executable, "add_user.py", *args], cwd=REPO_ROOT, env=env,
        capture_output=True, text=True, timeout=15,
    )


def test_admin_upgrade_preserves_populated_database_and_downgrade_loses_grants(migrated_db):
    path, env = migrated_db
    alembic(env, "downgrade", "0003_versioned_bom")
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA foreign_keys = ON")
        db.executescript("""
            INSERT INTO user (login, name, role) VALUES
                ('owner@example.invalid', 'Owner', 'engineer'),
                ('lead@example.invalid', 'Lead', 'lead'),
                ('viewer@example.invalid', 'Viewer', 'viewer');
            INSERT INTO part (number, project, subassembly, kind, description, created_by,
                              created_at, category, file_stem) VALUES
                ('GB4-ASM_Frame', 'GB4', 'Pan base', 'assembly', 'Frame',
                 'owner@example.invalid', '2025-01-01', 'ASM', 'GB4-ASM_Frame'),
                ('GB4-MEC_Bracket', 'GB4', 'Pan base', 'part', 'Bracket',
                 'owner@example.invalid', '2025-01-01', 'MEC', 'GB4-MEC_Bracket');
            INSERT INTO version (part_number, number, native_sha256, comment, author, created_at) VALUES
                ('GB4-ASM_Frame', 1, 'frame', '', 'owner@example.invalid', '2025-01-02'),
                ('GB4-MEC_Bracket', 1, 'bracket', '', 'owner@example.invalid', '2025-01-02');
            INSERT INTO lock (part_number, holder, since)
                VALUES ('GB4-ASM_Frame', 'lead@example.invalid', '2025-01-03');
            INSERT INTO bomlink (parent, parent_version, child, child_version, quantity, position)
                VALUES ('GB4-ASM_Frame', 1, 'GB4-MEC_Bracket', 1, 2, 0);
        """)
        users = db.execute("SELECT login, name, role FROM user ORDER BY login").fetchall()
        tables = ("part", "version", "lock", "bomlink")
        references = {table: db.execute(f"SELECT * FROM {table}").fetchall() for table in tables}

        alembic(env, "upgrade", "head")
        assert db.execute("SELECT login, name, role, is_admin FROM user ORDER BY login").fetchall() == [
            (*user, 0) for user in users
        ]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        for table in tables:
            assert db.execute(f"SELECT * FROM {table}").fetchall() == references[table]
        with db:
            db.execute("UPDATE user SET is_admin = 1 WHERE role = 'engineer'")

        alembic(env, "downgrade", "0003_versioned_bom")
        assert [column[1] for column in db.execute("PRAGMA table_info(user)")] == ["login", "name", "role"]
        assert db.execute("SELECT login, name, role FROM user ORDER BY login").fetchall() == users
        for table in tables:
            assert db.execute(f"SELECT * FROM {table}").fetchall() == references[table]
        alembic(env, "upgrade", "head")
        assert db.execute("SELECT DISTINCT is_admin FROM user").fetchall() == [(0,)]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_admin_cli_changes_only_the_requested_flag(migrated_db):
    path, env = migrated_db
    with closing(sqlite3.connect(path)) as db:
        with db:
            db.execute("INSERT INTO user (login, name, role) VALUES (?, 'Original', 'lead')", (LOGIN,))
        assert db.execute("SELECT is_admin FROM user WHERE login = ?", (LOGIN,)).fetchone() == (0,)
        with pytest.raises(sqlite3.IntegrityError, match="NOT NULL"), db:
            db.execute("UPDATE user SET is_admin = NULL WHERE login = ?", (LOGIN,))

        result = user_command(env, "--grant-admin", LOGIN)
        assert result.returncode == 0, result.stderr
        assert db.execute("SELECT name, role, is_admin FROM user WHERE login = ?", (LOGIN,)).fetchone() == (
            "Original", "lead", 1,
        )
        result = user_command(env, LOGIN, "Updated", "engineer")
        assert result.returncode == 0, result.stderr
        assert db.execute("SELECT name, role, is_admin FROM user WHERE login = ?", (LOGIN,)).fetchone() == (
            "Updated", "engineer", 1,
        )
        result = user_command(env, "--revoke-admin", LOGIN)
        assert result.returncode == 0, result.stderr
        assert db.execute("SELECT name, role, is_admin FROM user WHERE login = ?", (LOGIN,)).fetchone() == (
            "Updated", "engineer", 0,
        )
        result = user_command(env, "new-admin-test@example.invalid", "New", "engineer")
        assert result.returncode == 0, result.stderr
        assert db.execute("SELECT DISTINCT is_admin FROM user").fetchall() == [(0,)]


def test_admin_cli_rejects_invalid_operations_and_rolls_back_failed_updates(migrated_db):
    path, env = migrated_db
    with closing(sqlite3.connect(path)) as db:
        with db:
            db.execute("INSERT INTO user (login, name, role) VALUES (?, 'Original', 'engineer')", (LOGIN,))
        original = db.execute("SELECT * FROM user").fetchall()
        for flag in ("--grant-admin", "--revoke-admin"):
            result = user_command(env, flag, "missing@example.invalid")
            assert result.returncode != 0
            assert "Unknown login" in result.stderr
        result = user_command(env, "--grant-admin", LOGIN, "--revoke-admin", LOGIN)
        assert result.returncode != 0
        assert "not allowed with" in result.stderr
        result = user_command(env, LOGIN, "Original", "engineer", "--grant-admin", LOGIN)
        assert result.returncode != 0
        assert "cannot be combined" in result.stderr
        result = user_command({key: value for key, value in env.items() if key != "DB_URL"}, "--grant-admin", LOGIN)
        assert result.returncode != 0
        assert "Set DB_URL explicitly" in result.stderr
        assert db.execute("SELECT * FROM user").fetchall() == original

        with db:
            db.execute("""
                CREATE TRIGGER reject_admin_change AFTER UPDATE OF is_admin ON user
                BEGIN SELECT RAISE(ABORT, 'test admin update failure'); END
            """)
        result = user_command(env, "--grant-admin", LOGIN)
        assert result.returncode != 0
        assert "test admin update failure" in result.stderr
        assert db.execute("SELECT * FROM user").fetchall() == original
