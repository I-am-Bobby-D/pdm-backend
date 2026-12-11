# PDM backend

## Architecture

- `main.py` exposes `main:app`, a FastAPI application for parts, checkout and check-in, version downloads, and bill of materials (BOM) lookups. Part creation reserves a number and locks the part in one database transaction. Check-in commits the version, assembly BOM changes, and lock removal together.
- `db.py` provides request-scoped SQLModel sessions backed by SQLite with WAL, foreign keys, and a busy timeout. `models.py` defines users, counters, parts, versions, checkout locks, and BOM links. Apply Alembic migrations with an explicit `DB_URL` before starting the API.
- `auth.py` resolves `Tailscale-User-Login` against registered users and limits write endpoints to `engineer` and `lead`. `DEV_USER` is a fallback only under `PDM_ENV=development` or `PDM_ENV=test`. `add_user.py` inserts or updates a registered user in the configured database.
- `storage.py` streams CAD uploads into a SHA-256-addressed vault at `objects/<first-two-hex>/<digest>`. Versions store the hashes for the native file and optional STEP file.

## Development rules

- Obtain explicit approval before modifying production databases or vaults, system services, SSH or Tailscale configuration, or any files outside the repository. Never use `sudo`, push commits, or rewrite Git history.
- Preserve existing API contracts unless explicitly instructed otherwise, including routes, request and response formats, status codes, and authorization rules.
- Use a fresh temporary directory inside the repository for every test run. Before importing `main.py`, starting Uvicorn, or running `add_user.py`, set `DB_URL="sqlite:///$test_root/pdm.db"` and `VAULT_DIR="$test_root/vault"`, where `test_root` is the absolute path to that directory. Use `PDM_ENV=test` and test-only users. The defaults point to `/opt/pdm-api/pdm.db` and `./vault`.
- Use `fastapi.testclient.TestClient` for automated endpoint and integration tests when sandbox socket restrictions prevent live HTTP requests. Keep the sandbox restrictions enabled. If a live HTTP smoke test is necessary, give the user the `curl` commands and expected responses for the isolated instance.
- `stress_test.py` creates 50 parts through `127.0.0.1:8000`. Run it only when that address is confirmed to serve a dedicated test instance using the temporary database and vault. It uses `requests`, which is absent from `requirements.txt`.
- Keep databases, SQLite sidecars, and vault contents out of commits. Check Git status and report any discrepancies after the work.
