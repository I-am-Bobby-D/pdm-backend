import os
import socket
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest


REPO_ROOT = Path(__file__).resolve().parents[1]
USERS = (
    ("engineer1@example.invalid", "Engineer One", "engineer"),
    ("engineer2@example.invalid", "Engineer Two", "engineer"),
    ("viewer@example.invalid", "Test Viewer", "viewer"),
    ("lead@example.invalid", "Test Lead", "lead"),
)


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


@pytest.fixture(scope="session")
def client(test_env):
    preloaded = {"main", "db", "auth", "models", "storage"} & sys.modules.keys()
    if preloaded:
        pytest.fail(f"Application modules imported before test setup: {sorted(preloaded)}")

    # Asyncio uses a socket pair to wake TestClient's event loop from another
    # thread. A blocked send can leave the blocking portal waiting indefinitely.
    try:
        sender, receiver = socket.socketpair()
        with sender, receiver:
            sender.sendall(b"\0")
    except PermissionError as exc:
        pytest.fail(f"TestClient requires local socket-pair I/O: {exc}", pytrace=False)

    from fastapi.testclient import TestClient
    from sqlmodel import Session

    from db import engine
    from storage import VAULT

    try:
        # main creates tables on import, so validate both paths first.
        if engine.url.render_as_string() != test_env["DB_URL"]:
            pytest.fail("The application engine is not configured for the test database")
        if VAULT.resolve() != Path(test_env["VAULT_DIR"]):
            pytest.fail("The application vault is not configured for the test vault")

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
