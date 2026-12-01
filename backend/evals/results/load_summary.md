# Load test results: 2026-11-30 (local, after the D58 query fixes)

**These numbers come from a laptop, not production.** Same machine, dataset, scenarios and
SLO as the first run (`load_summary_before.md`): one 4-core / 15 GB machine ran the API
(uvicorn, 4 workers), embedded PostgreSQL 16 and Locust together. Absolute figures are a
lower bound; compare them with the before run, not with production.

Full data: `load_latest.json` (before: `load_latest_before.json`) and the SQL profiles
`load_profile_before.json` / `load_profile_after.json`. Raw Locust CSVs are written to
`load_raw/` when you run the scenarios; they are not committed.

**SLO:** p95 ≤ 2,000 ms and error rate ≤ 1 %.

## Results (before → after)

| Scenario | Users | RPS | p50 ms | p95 ms | p99 ms | Errors | SLO |
|---|---|---|---|---|---|---|---|
| smoke | 5 | 3.2 → 3.6 | 52 → 38 | 470 → 190 | 1,100 → 730 | 0 % | ✅ |
| cap_15 | 15 | 8.5 → 11.2 | 91 → 30 | 2,000 → 140 | 5,200 → 430 | 0 % | ✅ |
| cap_30 | 30 | 13.8 → 21.2 | 170 → 34 | 3,700 → 170 | 11,000 → 460 | 0 % | ❌ → ✅ |
| load | 50 | 20.1 → 35.8 | 290 → 39 | 5,300 → 210 | 11,000 → 450 | 0 % | ❌ → ✅ |
| stress_100 | 100 | 22.7 → 58.3 | 980 → 120 | 10,000 → 1,300 | 24,000 → 5,100 | 0.15 → 0 % | ❌ → ✅ |
| stress_150 | 150 | 19.3 → 62.7 | 4,300 → 690 | 14,000 → 2,600 | 35,000 → 9,100 | 0.04 → 0.12 % | ❌ |
| stress_200 | 200 | 15.4 → 61.4 | 7,600 → 1,500 | 23,000 → 4,100 | 39,000 → 9,100 | 0.05 → 0.33 % | ❌ |
| stress_300 | 300 | 11.4 → 57.4 | 11,000 → 1,100 | 42,000 → 21,000 | 68,000 → 33,000 | 19 → 3.8 % | ❌ |
| spike (0→200 in 2 s) | 200 | 19.1 → 49.8 | 2,500 → 790 | 31,000 → 12,000 | 62,000 → 21,000 | 5 → 1.1 % | ❌ |
| 1 worker, 50 users | 50 | 9.0 → 32.3 | 3,000 → 140 | 8,800 → 660 | 24,000 → 1,200 | 0 % | ❌ → ✅ |

- **Capacity within the SLO:** about 15 → about 100 concurrent active users on this machine.
- **Breaking point:** latency now breaches the SLO at 150 users (was 30).
- **Throughput no longer collapses:** it plateaus at about 60 RPS, the CPU limit of this
  laptop, instead of falling from 23 RPS as load grows.

## Errors

- **Zero 500s** (was 131 pool-timeout 500s). The server logs contain no tracebacks.
- Under overload (150+ users) the API now answers **503 "server busy", `Retry-After: 2`**
  when no DB connection frees up within `DB_POOL_TIMEOUT` (10 s): 323 such responses.
- 39 connection resets / remote disconnects at 300 users and in the spike: the laptop
  running both client and server was saturated.

## SQL statements per request (no-load profile)

| Endpoint | Before | After | ms before → after |
|---|---|---|---|
| `GET /invoices` | 2,048 | 27 | 5,095 → 135 |
| `GET /shortages` | 919 | 11 | 1,102 → 28 |
| `GET /reports/finance` | 628 | 28 | 1,046 → 97 |
| `GET /reports/procurement` | 371 | 32 | |
| `GET /reports/inventory` | 363 | 29 | |
| `GET /requirements` | 258 | 10 | |
| `GET /requisitions?to_issue` | 208 | 9 | |
| `GET /receipts` | 171 | 11 | |
| `GET /requirements/{id}/comparison` | 86 | 49 | |
| `GET /invoices/{id}` | 58 | 27 | |

## What changed (D58)

1. Relationships that were eager everywhere (`Material.barcodes`, supplier contacts and
   materials, requirement lines) are lazy; list endpoints `selectinload` what they show.
2. Invoice reconciliation, the finance/procurement/inventory reports and receipts prefetch
   the facts for the whole page in a few grouped queries (`prefetch_po_facts`).
3. `/shortages` and `/requisitions?to_issue` filter, count and page in SQL.
4. Pool: 10 + 10 overflow per process, 10 s timeout, 503 on timeout or lost DB connection.

All 136 recorded API responses (lists at several pages, details, reports, xlsx exports)
were byte-identical before and after; 109 tests pass.

## Still worth doing

- Cache `/reports/*` for 30–60 s; `.xlsx` export is now the slowest read (p95 780 ms).
- `POST /auth/login` (p50 560 ms) is password hashing by design.
- Re-run against Render + Supabase once deployed to size the instances.
