# Load tests

Role-weighted load tests for the API with [Locust](https://locust.io). Simulated users log in
once, then click through the same endpoints the Next.js pages call. Each user waits 1–4 s
between actions. Store, production, buyer, finance and director users are mixed in a
4 : 4 : 3 : 1 : 1 ratio. About 7 % of requests are writes: requisitions and rating
recalculations.

| File | What it does |
|---|---|
| `env.sh` | Points the backend at the disposable `apex_load` DB. Every value is set explicitly, so a repo-root `.env` (Supabase, Gemini) never leaks in. |
| `reset_db.sh` | Drops and recreates `apex_load`, then runs `alembic upgrade head` and `scripts.seed --demo`. Refuses any other DB. |
| `seed_volume.py` | Builds realistic volume through the real API (in-process). See below. Takes about 6 min. `--scale` multiplies all volumes. |
| `locustfile.py` | The user classes and their tasks. |
| `run_scenarios.sh` | Runs the scenarios headless and writes CSVs to `../results/load_raw/`. |
| `profile_endpoints.py` | Measures SQL statements and SQL time per request with no load, flags N+1 patterns, and runs `EXPLAIN ANALYZE` on the costliest queries. |
| `summarize.py` | Combines the CSVs and the profile into `../results/load_latest.json`. |

`seed_volume.py` generates:
- 200 materials and 40 suppliers, each material mapped to 3–5 suppliers.
- Opening stock plus transfers and damages, for over 1,000 ledger rows.
- 320 requisitions.
- 90 requirements, each taken through RFQ → 3 validated quotes → approved PO. About 75 % go
  on to receipt and inspection, and about 80 % of those to an invoice. Some invoices are
  approved and paid.

## Run locally

```bash
cd backend
evals/load/reset_db.sh                                   # fresh apex_load (local Postgres)
. evals/load/env.sh && .venv/bin/python -m evals.load.seed_volume
.venv/bin/python -m evals.load.profile_endpoints          # SQL per request, no load
evals/load/run_scenarios.sh                               # starts uvicorn :8200 itself, ~25 min
.venv/bin/python -m evals.load.summarize
```

Run a subset with `evals/load/run_scenarios.sh smoke load`. Use `WORKERS=8` to change the
uvicorn process count. Pool sizing can be tested with `DB_POOL_SIZE` / `DB_MAX_OVERFLOW`.

| Scenario | Users | Ramp | Duration | Purpose |
|---|---|---|---|---|
| smoke | 5 | 5/s | 1 min | Everything answers; baseline latency |
| load | 50 | 5/s | 5 min | Realistic shift; steady-state per-endpoint numbers |
| stress_100 … 300 | 100/150/200/300 | 20/s | 2 min each | Find the breaking point |
| spike | 200 | 100/s | 2 min | Sudden surge, e.g. shift start |
| single_w1_50 | 50 | 5/s | 2 min | Same load on 1 worker process, for comparison |

The SLO used for verdicts: p95 ≤ 2000 ms and errors ≤ 1 %.

## Run against the deployed API (Render)

**Only run this against staging.** The tests write real requisitions and rating snapshots.
The demo users must exist (`SEED_DEMO=true`), and `finance2@apex.local` is optional.

```bash
HOST=https://<your-api>.onrender.com evals/load/run_scenarios.sh smoke load
.venv/bin/python -m evals.load.summarize --env "Render <plan>, Supabase <region/plan>"
```

Or start the Locust web UI:

```bash
.venv/bin/locust -f evals/load/locustfile.py --host https://<your-api>.onrender.com
```

Things to know before running it:
- **Starter plans:** they have little CPU, so start with smoke.
- **Login is deliberately slow:** password hashing makes every login expensive. A spike makes
  this visible on small instances.
- **Supabase pooler:** the connection limit is per project. Keep
  `workers × (DB_POOL_SIZE + DB_MAX_OVERFLOW)` under it.

## Reading the numbers

The local results in `../results/` were measured on a 4-core laptop. The API, Postgres
(embedded, default 128 MB shared buffers) and Locust all shared that laptop, so absolute
numbers are a lower bound, not a production capacity figure. The relative findings carry
over to production: which endpoints are slow, SQL statement counts, N+1 patterns, and where
errors start.
