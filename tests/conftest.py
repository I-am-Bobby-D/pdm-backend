import os
import socket
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp

import pytest


REPO_ROOT = Path(__file__).resolve().parents[1]
USERS = (
    ("engineer1@example.invalid", "Engineer One", "engineer"),
    ("engineer2@example.invalid", "Engineer Two", "engineer"),
    ("viewer@example.invalid", "Test Viewer", "viewer"),
    ("lead@example.invalid", "Test Lead", "lead"),
)


def alembic(env, *args, check=True, capture_output=True):
    try:
        return subprocess.run(
            [sys.executable, "-m", "alembic", *args],
            cwd=REPO_ROOT, env=env, capture_output=capture_output, text=True,
            check=check, timeout=30,
        )
    except subprocess.TimeoutExpired as exc:
        exc.add_note(f"Alembic {' '.join(args)} timed out for test database {env['DB_URL']}")
        raise


@pytest.fixture(scope="session")
def test_env():
    with TemporaryDirectory(prefix=".pdm-test.", dir=REPO_ROOT) as directory:
        root = Path(directory).resolve()
        vault = root / "vault"
        vault.mkdir()
        with pytest.MonkeyPatch.context() as env:
            env.setenv("PDM_ENV", "test")
            env.setenv("DB_URL", f"sqlite:///{root / 'pdm.db'}")
            env.setenv("VAULT_DIR", str(vault))
            env.delenv("DEV_USER", raising=False)
            env.chdir(root)
            yield os.environ.copy()


@pytest.fixture
def migrated_db(test_env):
    root = Path(mkdtemp(prefix="fresh-", dir=Path(test_env["VAULT_DIR"]).parent))
    vault = root / "vault"
    vault.mkdir()
    path = root / "pdm.db"
    env = {**test_env, "DB_URL": f"sqlite:///{path}", "VAULT_DIR": str(vault)}
    alembic(env, "upgrade", "head", capture_output=False)
    return path, env


@pytest.fixture(scope="session")
def testclient_socket():
    # Asyncio uses a socket pair to wake TestClient's event loop from another
    # thread. A blocked send can leave the blocking portal waiting indefinitely.
    try:
        sender, receiver = socket.socketpair()
        with sender, receiver:
            sender.sendall(b"\0")
    except PermissionError as exc:
        pytest.skip(f"Blocked: TestClient requires local socket-pair I/O: {exc}")


@pytest.fixture(scope="session")
def client(test_env, testclient_socket):
    preloaded = {"main", "db", "auth", "models", "storage"} & sys.modules.keys()
    if preloaded:
        pytest.fail(f"Application modules imported before test setup: {sorted(preloaded)}")

    from alembic import command
    from alembic.config import Config
    from fastapi.testclient import TestClient
    from sqlmodel import Session

    from db import engine
    from storage import VAULT

    try:
        if engine.url.render_as_string() != test_env["DB_URL"]:
            pytest.fail("The application engine is not configured for the test database")
        if VAULT.resolve() != Path(test_env["VAULT_DIR"]):
            pytest.fail("The application vault is not configured for the test vault")

        command.upgrade(Config(str(REPO_ROOT / "alembic.ini")), "head")

        from main import app
        from models import User

        with Session(engine) as session:
            session.add_all(
                User(login=login, name=name, role=role) for login, name, role in USERS
            )
            session.commit()

        with TestClient(app) as test_client:
            yield test_client
    finally:
        engine.dispose()
