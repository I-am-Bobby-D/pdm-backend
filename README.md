# PDM API

The PDM backend is a FastAPI service for part numbering, checkout and check-in, CAD versions, and assembly bills of materials. It stores metadata in SQLite and CAD files in a vault addressed by SHA-256 hashes.

## Python setup

Run these commands from the repository root. The current checkout uses Python 3.12. Create `.venv` on a fresh checkout, then activate it and install the dependencies.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

## Database migrations

Run Alembic from the repository root with the virtual environment active. Set
`DB_URL` explicitly to the intended SQLite file using an absolute path
(`sqlite:////absolute/path/pdm.db`). The API and user provisioning expect the
schema to be in place before they run.

```sh
python -m alembic upgrade head
python -m alembic current
python -m alembic history
```

Use `upgrade head` for a new database or an existing database already managed
by Alembic. For schema changes, run
`python -m alembic revision --autogenerate -m "description"` against a
disposable database at the current head. Review the
generated operations and test them on disposable data. SQLite schema alterations
use Alembic batch operations. Check integrity and foreign keys after migrations.

### Back up and recover

Before stamping or upgrading an existing database, stop the API and any other
writers. Take a consistent SQLite backup using SQLite's backup API
(`sqlite3.Connection.backup` in Python) or the SQLite shell's `.backup` command.
In WAL mode, copying the main database file alone can omit committed records.
Back up the vault from the same maintenance window so the database's file hashes
refer to objects in the snapshot. Keep the backup separate from the working
database and verify that it opens, passes `PRAGMA integrity_check` and
`PRAGMA foreign_key_check`, and has the expected records and vault objects.

If a migration or validation fails, keep writers stopped and retain the failed
database and its sidecars for diagnosis. Restore the verified database and vault
into clean paths, use the application revision that matches the restored schema,
and verify the restored records and endpoint behavior before resuming writes.
When restoring to the original path, move the old database and its sidecars out
together while all connections are closed. Test any retry on a backup copy first.
Downgrading to `base` drops all six PDM tables and their records.

### Baseline a database created before Alembic

1. With writers stopped, make and verify the backup above. Rehearse the baseline
   on a disposable copy before proceeding with an existing deployment.
2. Set `DB_URL` to a separate, empty reference database and run
   `python -m alembic upgrade 0001_initial`.
3. Compare the candidate database with the reference using the SQLite shell's
   `.schema` or the SQL definitions in `sqlite_schema`. Compare all six tables
   (`user`, `counter`, `part`, `version`, `lock`, and `bomlink`), including
   types, nullability, defaults, primary keys, foreign keys, unique constraints,
   and indexes. The reference also contains Alembic's `alembic_version` table.
   Resolve any schema differences before stamping, and confirm that the
   candidate passes `PRAGMA integrity_check` (`ok`) and
   `PRAGMA foreign_key_check` (zero rows).
4. Set `DB_URL` to the verified candidate. Run the following commands. Stamping
   records the baseline revision without executing its table creation or
   changing PDM records.

   ```sh
   python -m alembic stamp 0001_initial
   python -m alembic current
   python -m alembic upgrade head
   ```

5. Check the resulting revision, integrity, and expected records before
   restarting the service and validating API access.

### Organization and assigned names

Revision `0002_organization` seeds project `GB4` with Pan base, Tilt mechanism,
and Laser mount, and categories `MEC`, `ASM`, `ELE`, and `PUR`. Project and
category codes remain the identifiers used in part numbering. `GET /projects`
lists the configured organization from the database. Part creation keeps the
existing response fields and persists the assigned filename stem and folder
slug for subsequent use.

The migration requires a live SQLite connection. Rehearse it on a backup copy
before deployment. It recognizes legacy numbers of the form
`<stored project>-<known category>-<serial>`, with a positive serial padded
to at least four digits as in the old allocator. It derives filenames and
folders from the stored description and subassembly using the original slug
algorithm. It cannot recover names from historical descriptions or paths
recorded only outside the database.

Preflight stops on invalid references, unrecognized numbers, invalid path
components, or case-insensitive folder collisions. Correct the source data only
after reviewing those diagnostics. Existing counters advance only when needed
to clear retained part numbers. A missing counter starts above the highest
retained serial for its prefix. Allocation history missing from both parts and
counters cannot be recovered from the database.

Downgrading to `0001_initial` removes organization records and the assigned
filename columns while retaining legacy records and the advanced counters.
Use the verified backup if recovery requires those organization records or
assigned names.

### SolidWorks add-in discovery endpoints

Both endpoints use the same authentication as `GET /projects` today. Any
registered role can read the organization and category configuration.

- `GET /projects` returns a JSON object keyed by project code. Each value is an
  array of subassembly names, with `[]` for projects that have none.
- `GET /categories` returns HTTP 200 with a JSON array sorted by category code.
  Each item contains the string fields `code` and `name`. An empty catalog
  returns `[]`. The add-in should display `name` and send `code` as the
  `category` field of `POST /parts`.

  ```json
  [
    {"code": "ASM", "name": "Assembly"},
    {"code": "ELE", "name": "Electrical"},
    {"code": "MEC", "name": "Mechanical"},
    {"code": "PUR", "name": "Purchased"}
  ]
  ```

Part creation still returns `number`, `file_name` (the assigned stem without
an extension), and `folder` (project code plus the stored folder slug).
Native downloads use the assigned stem with `.SLDPRT` or `.SLDASM` based on
`kind`, and STEP downloads use `.step`. Existing part response fields are
preserved.

### Provision organization records on the server

Run these commands from the repository root with the virtual environment active.
Set `DB_URL` to the intended, already migrated SQLite file.

```sh
export DB_URL=sqlite:////absolute/path/pdm.db
python provision_org.py project GB5 "Gearbox 5"
python provision_org.py category FIX "Fixtures"
python provision_org.py subassembly GB5 "Sensor mounts"
```

Project and category codes use uppercase ASCII letters and digits. New project
codes may also contain internal hyphens. Subassembly names are scoped to an
existing project. The CLI derives the folder slug from the name, rejects unsafe
path components and duplicate records, and checks slug collisions without
regard to case within that project.

Remote organization writes are planned for administrator-only management after
the `is_admin` migration. Proposed creation endpoints are `POST /projects`,
`POST /projects/{project_code}/subassemblies`, and `POST /categories`. Until
that migration and its authorization checks are in place, use the server CLI for
all organization writes.

## Automated endpoint and integration tests

Run from the repository root with the virtual environment active.

```sh
python -m pip install -r requirements-test.txt
python -m pytest
```

The suite uses FastAPI's `TestClient` without opening a listening socket. Each run creates a temporary on-disk SQLite database and vault inside the repository and removes them at teardown. The production authentication check runs in a separate Python process with the same isolated paths.

TestClient's asyncio backend needs Unix-domain socket-pair I/O to wake its event loop. If the sandbox denies that operation, allow local socket-pair I/O for the pytest process while keeping TCP listening sockets and external network access restricted.

## Run the API with isolated test data

The Uvicorn entry point is `main:app`. Set `DB_URL` and `VAULT_DIR`, then migrate the database before launching Uvicorn or running `add_user.py`. The defaults are `/opt/pdm-api/pdm.db` and `./vault`.

Create a new scratch directory for each run. The test account provides the local authentication fallback under `PDM_ENV=test`. Production uses the `Tailscale-User-Login` header for registered users.

```sh
test_root=$(mktemp -d "$PWD/.pdm-test.XXXXXX") || exit 1
export DB_URL="sqlite:///$test_root/pdm.db"
export VAULT_DIR="$test_root/vault"
export PDM_ENV=test DEV_USER=pdm-test@example.invalid
python -m alembic upgrade head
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
