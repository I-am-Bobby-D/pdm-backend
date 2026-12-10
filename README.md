# PDM API

The PDM backend is a FastAPI service for part numbering, checkout and check-in, CAD versions, and assembly bills of materials. It stores metadata in SQLite and CAD files in a vault addressed by SHA-256 hashes.

## Python setup

Run these commands from the repository root. The current checkout uses Python 3.12. Create `.venv` on a fresh checkout, then activate it and install the dependencies.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

## Automated endpoint and integration tests

Run from the repository root with the virtual environment active.

```sh
python -m pip install -r requirements-test.txt
python -m pytest
```

The suite uses FastAPI's `TestClient` without opening a listening socket. Each run creates a temporary on-disk SQLite database and vault inside the repository and removes them at teardown. The production authentication check runs in a separate Python process with the same isolated paths.

TestClient's asyncio backend needs Unix-domain socket-pair I/O to wake its event loop. If the sandbox denies that operation, allow local socket-pair I/O for the pytest process while keeping TCP listening sockets and external network access restricted.

## Run the API with isolated test data

The Uvicorn entry point is `main:app`. Importing it creates missing tables, so set `DB_URL` and `VAULT_DIR` before launching Uvicorn or running `add_user.py`. The defaults are `/opt/pdm-api/pdm.db` and `./vault`.

Create a new scratch directory for each run. The test account provides the local authentication fallback under `PDM_ENV=test`. Production uses the `Tailscale-User-Login` header for registered users.

```sh
test_root=$(mktemp -d "$PWD/.pdm-test.XXXXXX") || exit 1
export DB_URL="sqlite:///$test_root/pdm.db"
export VAULT_DIR="$test_root/vault"
export PDM_ENV=test DEV_USER=pdm-test@example.invalid
python add_user.py "$DEV_USER" "PDM Test" engineer
python -m uvicorn main:app --host 127.0.0.1 --port 8001
```

In a second terminal, check that the server is healthy and returns the test account.

```sh
curl --fail --silent --show-error http://127.0.0.1:8001/health
curl --fail --silent --show-error http://127.0.0.1:8001/me
```

Both requests should return HTTP 200. `/health` returns `{"ok":true}`. `/me` returns `{"login":"pdm-test@example.invalid","name":"PDM Test","role":"engineer"}`.

## Optional part-number stress test

`stress_test.py` creates 50 parts at the hard-coded address `127.0.0.1:8000`. If port 8000 is free, stop the test server and restart it from the same shell with `--port 8000`. Confirm the new Uvicorn process started and `/me` on port 8000 returns `pdm-test@example.invalid` before running the script in a second terminal with `.venv` active. The script needs `requests`, which is separate from the API dependencies.

```sh
python -m pip install requests
python stress_test.py
```

Stop the test server before removing its `.pdm-test.*` directory.
