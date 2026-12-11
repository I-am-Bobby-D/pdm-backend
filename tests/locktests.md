# Checkout and undo-checkout tests

The full pytest suite passed **21 tests in 8.78 seconds**, including **9 lock tests**. FastAPI TestClient used a temporary on-disk SQLite database and vault.

## Sequential behavior

| Scenario | Checkout | Undo checkout |
| --- | --- | --- |
| Part does not exist | HTTP 404, `Unknown part` | HTTP 404, `Unknown part` |
| Part is unlocked | HTTP 200, acquires the lock | HTTP 200, returns `{"locked_by": null}` |
| Caller owns the lock | HTTP 200, preserves the original lock timestamp | HTTP 200, releases the lock |
| Another user owns the lock | HTTP 409, identifies the holder | HTTP 403, identifies the holder |
| Caller is a viewer | HTTP 403 | HTTP 403 |

The tests verify that denied requests preserve the stored lock and that a lead cannot undo another user's checkout.

## Concurrency and database errors

- Two engineers competing for an unlocked part receive one HTTP 200 and one HTTP 409. The stored owner matches the successful response.
- When the owner undoes a checkout while another engineer attempts checkout, the outcome matches one of the two valid transaction orders. The final lock state matches the responses.
- A separate SQLite writer holds the write slot past the busy timeout. Both operations return HTTP 503 with `Retry-After: 1`, preserve the existing lock, and allow a later retry to succeed.
- An unexpected foreign-key violation propagates as an integrity error and leaves the part unlocked.
