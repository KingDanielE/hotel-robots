# Phase 3 - Mock PMS

Phase 3 exposes the required Partner API over real local HTTP and keeps the deterministic in-process form for fast tests.

## Start The HTTP Service

From the repository root:

```powershell
python -m app.pms.http_server
```

Default URL: `http://127.0.0.1:8430`.

By default, one simulated PMS minute passes per real second. The standalone service splits the field's roughly 10% failure behavior into 5% HTTP 500s and 5% no-reply timeouts. Tests can set both rates to zero or force the next failure deterministically.

## Required Endpoints

- `GET /pms/v1/rooms`
- `GET /pms/v1/requests?since=<cursor>&limit=<n>`
- `POST /pms/v1/requests/{id}/status`

Only `accepted`, `completed`, and `rejected` are accepted. Notes are required, and status callbacks for unknown request IDs return 404.

`PmsClient` can use either `base_url=` for real HTTP or an injected `MockPmsService` in tests. The poller uses the same client contract in both cases.

## Feed Behavior

- All eight supplied records are served at their specified simulated minute, including the repeated `req_2001`.
- Cursors advance using `next_cursor`; the poller continues while `has_more` is true.
- Fetch failure does not advance the cursor or remove requests.
- `SystemState` deduplicates by PMS request ID, so repeats create no second job.
- Invalid rooms, ambiguous text such as "the usual", and unsupported items create no robot job and are reported as rejected with a useful note.
- Valid assigned, queued, and human-owned requests are reported accepted.

## Durable Status Outbox

A status callback may fail after a job has already been created and the request cursor has advanced. `PmsPoller` therefore stores failed callbacks in an in-memory outbox and retries them on later polls. It never recreates the job to recover a callback.

`report_job_update(job_id)` handles later lifecycle changes:

- done -> `completed`
- handed to a person -> `accepted`, with escalation detail in the note
- failed with nobody completing it -> `rejected`

Chat jobs have no PMS record and produce no PMS callback.

Run verification with:

```powershell
python -m unittest discover -s tests
```
