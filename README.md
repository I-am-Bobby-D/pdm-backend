# PDM API

The PDM backend is a FastAPI service for part keys, checkout and check-in, CAD versions, and assembly bills of materials. It stores metadata in SQLite and CAD files in a vault addressed by SHA-256 hashes.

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
category codes form the prefix of each part key. `GET /projects` lists the
configured organization from the database.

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
assigned names. The upgrade from `0001_initial` expects legacy numbered identifiers.

### Versioned assembly BOM

Revision `0003_versioned_bom` replaces the unversioned BOM table with links to
specific assembly and child versions. The migration requires an empty BOM
table in either direction. Once there are versioned links, use a paired database
and vault backup for recovery.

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

### Goose PDM part keys and versions

`POST /parts` returns `key`, `folder`, and `latest_version: null`. The key is
`<PROJECT>-<CAT>-<SERIAL>`, with a separate sequence for each project and
category. The serial is padded to at least four digits. The stored filename
stem is the key followed by `_` and the description slug, which must be 1 to
60 characters. Parts with the same description receive distinct keys and stems.
Creation checks the part out to the creator. Use `key` in part URLs, and read
`name` and `category` from part search and detail responses.

Check-in assigns the next version on the server, starting at 1 and ending at
9999. Clients may omit the multipart `version` field. When supplied, it must
match the version the server assigns, or the request returns `409`. Assembly
children specify `child`, `version`, and `quantity` to pin an exact child
version. The returned `file_name` is the stem without an extension, such as
`GB4-MEC-0003_Tilt-bracket`. Downloads append `.SLDPRT`, `.SLDASM`, or `.step`.
Existing description-key records retain their keys and version-specific
attachment names. The children endpoint reads the list stored for that assembly
version, and `where-used` reports references from the latest assembly versions.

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

Revision `0004_user_admin` adds a separate administrator flag. Existing and new
users start without administrator access. Granting it leaves the user's CAD
role in place, and changing a user's name or role preserves the flag. A lead
needs an explicit grant for administrator access.

To rehearse bootstrap and revocation, use an isolated SQLite database and vault.

```sh
test_root=$(mktemp -d "$PWD/.pdm-test.XXXXXX") || exit 1
export DB_URL="sqlite:///$test_root/pdm.db" VAULT_DIR="$test_root/vault" PDM_ENV=test
unset DEV_USER
mkdir "$VAULT_DIR"
python -m alembic upgrade head
python add_user.py admin-test@example.invalid "Test Engineer" engineer
python add_user.py --grant-admin admin-test@example.invalid
python add_user.py --revoke-admin admin-test@example.invalid
```

For an existing installation, set `DB_URL` explicitly to the migrated database
and use the registered user's exact login with `--grant-admin` or `--revoke-admin`.
Downgrading below `0004_user_admin` drops all administrator grants. Upgrading
again initializes each user's flag to false.

### Create organization records through the API

The creation endpoints require a registered user with an explicit administrator
grant. Any registered user can read the catalog. CAD write access continues to
depend on the engineer or lead role.

| Request | JSON body | HTTP 201 response |
| --- | --- | --- |
| `POST /projects` | `{"code":"LAB-7","name":"Test stand"}` | `{"code":"LAB-7","name":"Test stand"}` |
| `POST /projects/LAB-7/subassemblies` | `{"name":"Sensor mounts"}` | `{"project_code":"LAB-7","name":"Sensor mounts","folder_slug":"Sensor-mounts"}` |
| `POST /categories` | `{"code":"FIX","name":"Fixtures"}` | `{"code":"FIX","name":"Fixtures"}` |

The API rejects invalid codes, unsafe names, and extra body fields with `422`.
A missing project returns `404`. Duplicate codes, duplicate subassembly names,
and folder slug collisions return `409`. Missing identity returns `401`, and
unknown users or users without an administrator grant receive `403`. A busy
SQLite writer returns `503` with `Retry-After: 1`.

Categories are global. A new project appears in `GET /projects` with `[]` until
it has subassemblies. A subassembly is a project folder choice. Creating one
adds a catalog record and leaves CAD item creation to `POST /parts`.

### SolidWorks compatibility smoke test

1. As an administrator, configure `LAB-7`, `Sensor mounts`, and `FIX` in a fresh
   staging database. As an ordinary engineer, refresh the add-in's project,
   folder, and category lists.
2. Create a part and an assembly with the same description and `FIX` category.
   Check that they receive `LAB-7-FIX-0001` and `LAB-7-FIX-0002`, use
   `LAB-7/Sensor-mounts`, and are checked out to the engineer.
3. Check in the child with native and STEP files. Read the returned `version`
   and use it when checking in the assembly with the child and `quantity: 2`.
4. Reopen the add-in and confirm both version histories, the assembly's child,
   and the released checkout locks. Download the native and STEP files and
   verify both the bytes and the distinct `.SLDPRT`, `.SLDASM`, and `.step`
   attachment names.

The backend acceptance test covers this sequence through HTTP. Verification in
the SolidWorks client is pending.

## Automated endpoint and integration tests

Run from the repository root with the virtual environment active.

```sh
python -m pip install -r requirements-test.txt
python -m pytest
```

The suite uses FastAPI's `TestClient` without opening a listening socket. Each run creates a temporary on-disk SQLite database and vault inside the repository and removes them at teardown. The production authentication check runs in a separate Python process with the same isolated paths.

TestClient's asyncio backend needs Unix-domain socket-pair I/O to wake its event loop. If the sandbox denies that operation, allow local socket-pair I/O for the pytest process while keeping TCP listening sockets and external network access restricted.

## Continuous integration

The **PDM CI** workflow runs on pushes to `main` and pull requests targeting
`main`. On GitHub-hosted Ubuntu with Python 3.12, it installs
`requirements-test.txt`, runs `pip check`, and runs the complete pytest suite,
including the migration tests. The workflow fails for test failures or skips.
It also upgrades a separate fresh SQLite database to `head` and runs
`alembic check` to catch differences between the migrated schema and the models.
The tests and schema check use temporary SQLite databases and vaults.

In **Actions → PDM CI**, open a run and expand the failed step for details.
Download **pytest-report** under **Artifacts** to inspect `pytest.xml` for test
failures, errors, and skip reasons. The upload step runs after pytest succeeds
or fails and flags a missing report as an error. If setup failed before pytest
ran, open the failing setup step to see the error. The standalone schema check
reports its results in **Verify Alembic schema**. [GitHub artifact downloads](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/download-workflow-artifacts)

To require CI for merges, let the workflow complete successfully on GitHub.
Then open **Settings → Branches**, create or edit the branch protection rule
for `main`, and enable **Require status checks to pass before merging**. Select
**PDM tests (Python 3.12)** from GitHub Actions and save the rule. Keep that job
name stable so GitHub can match future runs to the required check.
[GitHub branch protection settings](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-protected-branches/managing-a-branch-protection-rule)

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

## Optional part-key stress test

`stress_test.py` creates 50 parts at the hard-coded address `127.0.0.1:8000`. If port 8000 is free, stop the test server and restart it from the same shell with `--port 8000`. Confirm the new Uvicorn process started and `/me` on port 8000 returns `pdm-test@example.invalid` before running the script in a second terminal with `.venv` active. The script needs `requests`, which is separate from the API dependencies.

```sh
python -m pip install requests
python tests/stress_test.py
```

Stop the test server before removing its `.pdm-test.*` directory.

## Docker staging on Tailscale

Run from the repository root on the staging host. Compose starts the `api`
service in the `pdm-staging` project, migrates its SQLite database before
serving requests, and keeps the database and vault in a staging volume. The API
runs in production mode with the development identity fallback disabled.

```sh
docker compose up --build -d
staging_port="${PDM_STAGING_PORT:-18080}"
curl --fail --silent --show-error "http://127.0.0.1:$staging_port/health"
```

When `/health` returns `{"ok":true}`, register each approved tester with their
exact Tailscale login and the appropriate PDM role. Existing tailnet members
can use this service through their current accounts.

```sh
docker compose exec api python add_user.py 'tester@example.com' 'Staging Tester' engineer
```

Keep the Docker port bound to host loopback. On the staging host, check the
existing Serve configuration and choose an unused HTTPS port that the tailnet
access policy allows for your testers. This example uses port `8443`.

```sh
tailscale serve status
tailscale serve --bg --https=8443 "http://127.0.0.1:$staging_port"
```

From a tester's Tailscale-connected device, open `/docs` on the HTTPS URL printed
by Serve. `GET /me` should return the registered login and PDM role. An
unregistered tailnet member gets `403`. `GET /projects` and `GET /categories`
show the seeded catalog.

An engineer can use `POST /parts` with project `GB4`, category `MEC`, subassembly
`Pan base`, kind `part`, and a description. Expect `201` with the next serial
`key`, `folder: "GB4/Pan-base"`, and `latest_version: null`.
Use that key for check-in with a `native` upload.
Expect `200` with `version: 1` and a `file_name` stem. The version's `native`
download appends `.SLDPRT` and returns the uploaded bytes. A `viewer` can read
the catalog and receives `403` when creating a part.
