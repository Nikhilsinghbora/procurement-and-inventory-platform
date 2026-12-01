# Load test results: 2026-11-30 (local)

**These numbers come from a laptop, not production.**
- **Hardware:** one 4-core / 15 GB machine ran the API (uvicorn, 4 workers), PostgreSQL 16
  (embedded, 128 MB shared buffers) and the Locust client together, with desktop apps open.
  Load average reached about 28 during stress.
- **How to read them:** absolute figures are a lower bound. The relative findings carry over
  to Render and Supabase: which endpoints are slow, how many SQL statements each request
  sends, where errors start, and why.

Full data: `load_latest.json` (structure documented in `evals/load/summarize.py`), the SQL
profile in `load_profile.json`, and raw Locust CSVs in `load_raw/`.

**Dataset**, built through the real API by `seed_volume.py`:
- 205 materials, 43 suppliers.
- 1,396 inventory transactions.
- 826 requisitions, 194 requirements.
- 90 RFQs, 270 quotations, 90 POs.
- 60 receipts with inspections.
- 50 invoices, 35 payments.
- 7,154 audit rows.

**SLO:** p95 ≤ 2,000 ms and error rate ≤ 1 %.

## Results

| Scenario | Users | RPS | p50 ms | p95 ms | p99 ms | Errors | SLO |
|---|---|---|---|---|---|---|---|
| smoke | 5 | 3.2 | 52 | 470 | 1,100 | 0 % | ✅ |
| cap_15 | 15 | 8.5 | 91 | 2,000 | 5,200 | 0 % | ✅ (at the limit) |
| cap_30 | 30 | 13.8 | 170 | 3,700 | 11,000 | 0 % | ❌ |
| load | 50 | 20.1 | 290 | 5,300 | 11,000 | 0 % | ❌ |
| stress_100 | 100 | 22.7 | 980 | 10,000 | 24,000 | 0.15 % | ❌ |
| stress_150 | 150 | 19.3 | 4,300 | 14,000 | 35,000 | 0.04 % | ❌ |
| stress_200 | 200 | 15.4 | 7,600 | 23,000 | 39,000 | 0.05 % | ❌ |
| stress_300 | 300 | 11.4 | 11,000 | 42,000 | 68,000 | 19 % | ❌ |
| spike (0→200 in 2 s) | 200 | 19.1 | 2,500 | 31,000 | 62,000 | 5 % | ❌ |
| 1 worker, 50 users | 50 | 9.0 | 3,000 | 8,800 | 24,000 | 0 % | ❌ |

- **Capacity within the SLO:** about 15 concurrent active users on this machine.
  Throughput peaks at about 23 requests/s, then falls as the server saturates.
- **Breaking point:**
  - Latency breaches the SLO at 30 users.
  - Errors start at about 100 users.
  - At 300 users, or during a spike, errors reach 5–19 %: pool timeouts and connection
    resets.
- **Four workers vs one:** at 50 users, 4 workers gave 2.2× the throughput of 1 worker
  (20.1 vs 9.0 RPS). The server is CPU-bound in Python; Locust used about 7 % CPU.
- **Most requests are fast:** the median request stays under 300 ms up to 50 users.
  A handful of endpoints, listed below, cause the tail latency, hold connections, and drag
  everything else down.

## Errors

All 131 server-side 500 errors were the same:
`sqlalchemy.exc.TimeoutError: QueuePool limit of size 5 overflow 10 reached, timeout 30`.

- Each uvicorn worker runs sync endpoints on a threadpool of up to 40 threads, but has only
  15 DB connections.
- Postgres sampling showed up to 60 of 61 connections `idle in transaction` and at most 4
  `active`. Requests hold their connection while Python builds the response, so the database
  itself is mostly idle.
- At 300 users and in the spike, clients also saw `ConnectionResetError` and
  `RemoteDisconnected`, which means the server was saturated.
- No data-integrity errors occurred. Every write either succeeded or failed cleanly.

## Slowest endpoints

Columns:
- p50 and p95: from the 50-user run.
- SQL per request: from the profile with no load.

| Endpoint | p50 / p95 under load | SQL statements per request | Likely cause |
|---|---|---|---|
| `GET /invoices` (50 rows) | 24 s / 32 s | **2,048** (2.6–5.1 s alone) | Runs `reconcile_po()` once per PO in the page. Each call rebuilds the PO receiving picture and lazy-loads lines and materials. |
| `GET /requirements` (50 rows) | 7.7 s / 13 s | 258–569 | Serialiser loads lines, shortages and materials per row. |
| `GET /reports/{name}` (finance / inventory / procurement) and `.xlsx` | 6.7 s / 11 s | 363–628 | Builders loop over POs, invoices and materials and query per item. The finance report reuses `reconcile_po`. |
| `GET /shortages?limit=1` (dashboard tile) | 8 s / 11 s | **919** | Serialises *every* open shortage, then slices in Python, so `limit` does nothing. |
| `GET /requisitions?to_issue=true&limit=1` (dashboard tile) | 3.4 s / 4.9 s | 208 | Same pattern: "issuable now" is computed in Python over all rows before paging. |
| `POST /suppliers/{id}/performance/recalculate` | 3.8 s / 6.7 s | n/a | Full metric recomputation plus an advisory lock per supplier. Expected to be heavy; it's queued, not interactive. |
| `GET /receipts` (50 rows) | 3.3 s / 4.9 s | 171 | Per-row lines, PO and material loads. |

**The common cause:** `Material.barcodes` is declared with `lazy="selectin"`
(`app/models/material.py:51`). Every place that loads a `Material` therefore fires an extra
`SELECT … FROM material_barcodes WHERE material_id IN (…)`, often with a single id. That one
statement was the costliest single statement for `/invoices`, `/reports/finance` and
`/requirements`. Each instance takes about 0.06 ms in the database; the cost is hundreds of
round trips and the ORM work around them.

The profile also flagged per-row repetition in these endpoints, though they're fast today:
- `/requisitions` (mine): 34 statements.
- `/requirements/{id}/comparison`: 86.
- `/invoices/{id}`: 58.

## Recommended fixes, in order of impact

1. **Remove the N+1 loads.**
   - Change `Material.barcodes` to `lazy="select"`, or `raiseload`, and add
     `selectinload(Material.barcodes)` only where barcodes are shown.
   - Eager-load list relationships with `selectinload` / `joinedload` in the `/invoices`,
     `/requirements`, `/receipts` and report queries.
   - Batch `reconcile_po`: compute receipts, inspections and invoices for all POs on the page
     in a few grouped queries, not one picture per PO.
   - Expected result: these endpoints drop from hundreds or thousands of statements to under
     about 15, and probably to under 200 ms.
2. **Page in SQL, not Python.** Push the `/shortages` filter (`requirement_id IS NULL`) and
   the `to_issue` condition into the query, or keep a precomputed flag. Make dashboard tiles
   use `COUNT(*)`.
3. **Fit the pool to the threadpool.** Requests currently wait for a connection while others
   sit idle in transaction.
   - Either raise the pool (`DB_POOL_SIZE=10`, `DB_MAX_OVERFLOW=20`) within the database's
     connection limit, or cap concurrency per worker (smaller anyio threadpool).
   - On the Supabase pooler, keep `workers × (pool + overflow)` under the pooler limit.
   - Lower `pool_timeout` from 30 s to about 5 s, so overload fails fast with a 503 instead
     of 30-second hangs.
4. **Cache the reports.** They are read-mostly, so cache `/reports/*` and `/supplier-ratings`
   for 30–60 s, or precompute them in the Celery beat job. The xlsx export can reuse the
   cached JSON.
5. **Scale out after the fixes, not before.** More workers help (4 workers gave 2.2× the
   1-worker throughput) but cost DB connections. Re-run `run_scenarios.sh` after fixes 1–3
   before sizing the Render instance.
6. **Login cost.** `POST /auth/login` takes about 0.9 s at p50 under load because of password
   hashing. That's fine for normal use, but a 200-user spike at shift start queues behind it.
   Consider a slightly longer token lifetime rather than a weaker hash.
