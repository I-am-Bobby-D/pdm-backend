# PDM API test results

## Pytest integration suite

**12 passed in 2.04 seconds** using FastAPI TestClient, a fresh on-disk SQLite database, and a temporary vault.

| Coverage | Cases passed |
| --- | ---: |
| Registered identities, missing and unknown identities, viewer permissions, and production rejection of `DEV_USER` | 8 |
| Native file upload and byte-for-byte download, including the attachment filename | 1 |
| Unknown version returns HTTP 404 with `No such part or version` | 1 |
| Unavailable STEP file returns HTTP 404 with `No such file` | 1 |
| Unique HTTP method and route registrations | 1 |

Earlier sandboxed runs returned `EPERM` on the local Unix socket-pair send that TestClient uses. The approved run outside that restriction passed. The narrow sandbox permission needed is local Unix socket-pair I/O for pytest.

## Live smoke test on port 8001

**Passed** on `127.0.0.1:8001`. The running Uvicorn processes were verified to use `PDM_ENV=test`, the database at `/tmp/pdm-test.pVkenm/pdm.db`, and the vault at `/tmp/pdm-test.pVkenm/vault` before the first write.

| Check | Observed result |
| --- | --- |
| Health and identity | HTTP 200 for `/health` and `/me`, with the seeded engineer identity |
| Create a part | HTTP 201 with part number `GB4-MEC-0001` |
| Check in a native file | HTTP 200 with `{"version":1}` |
| Download native version 1 | HTTP 200 with identical bytes and attachment filename `GB4-MEC-0001_Smoke-bracket.SLDPRT` |
| Request native version 2 | HTTP 404 with `No such part or version` |
| Request STEP for version 1 | HTTP 404 with `No such file` |
