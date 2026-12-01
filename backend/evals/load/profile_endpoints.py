"""Server-side profile: SQL statements, SQL time and wall time per request, no load.

Counts every statement SQLAlchemy sends while one request is handled (in-process TestClient),
which exposes N+1 query patterns that latency numbers alone hide. Also runs EXPLAIN ANALYZE on
the slowest single statement of the slowest endpoints.

    . evals/load/env.sh && .venv/bin/python -m evals.load.profile_endpoints
"""

import json
import os
import statistics
import sys
import time
from collections import defaultdict

if "apex_load" not in os.environ.get("DATABASE_URL", ""):
    sys.exit("Refusing to run: source evals/load/env.sh first (apex_load only).")

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event, text  # noqa: E402

from app.core.db import engine  # noqa: E402
from app.main import app  # noqa: E402

OUT = os.path.join(os.path.dirname(__file__), "..", "results", "load_profile.json")
STATE = {"on": False, "stmts": []}


@event.listens_for(engine, "before_cursor_execute")
def _before(conn, cursor, statement, params, context, executemany):
    conn.info.setdefault("t0", []).append(time.perf_counter())


@event.listens_for(engine, "after_cursor_execute")
def _after(conn, cursor, statement, params, context, executemany):
    t0 = conn.info["t0"].pop()
    if STATE["on"]:
        STATE["stmts"].append((time.perf_counter() - t0, statement, params))


def main():
    c = TestClient(app)

    def login(email, pw="Demo!Pass123"):
        r = c.post("/api/v1/auth/login", data={"username": email, "password": pw})
        r.raise_for_status()
        return {"Authorization": f"Bearer {r.json()['access_token']}"}

    buyer, director = login("buyer@apex.local"), login("director@apex.local")
    wh, fin, prod = (
        login("warehouse@apex.local"),
        login("finance@apex.local"),
        login("production@apex.local"),
    )
    g = lambda u, h, **kw: c.get(f"/api/v1{u}", headers=h, **kw)  # noqa: E731
    rfqs = g("/rfqs", buyer, params={"limit": 50}).json()["items"]
    rid = rfqs[0]["requirement_id"]
    sid = g("/suppliers", buyer, params={"limit": 5}).json()["items"][0]["id"]
    mid = g("/materials", buyer, params={"limit": 5}).json()["items"][0]["id"]
    inv = g("/invoices", fin, params={"limit": 5}).json()["items"]
    endpoints = [
        ("GET /auth/me", "/auth/me", buyer, {}),
        ("GET /notifications", "/notifications", buyer, {"limit": 20}),
        ("GET /inventory/summary", "/inventory/summary", wh, {}),
        ("GET /inventory/balances", "/inventory/balances", wh, {"material_id": mid}),
        ("GET /inventory/ledger", "/inventory/ledger", wh, {"limit": 50}),
        ("GET /materials", "/materials", buyer, {"limit": 50}),
        ("GET /materials/{id}/availability", f"/materials/{mid}/availability", prod, {}),
        ("GET /requisitions (mine)", "/requisitions", prod, {"scope": "mine", "limit": 50}),
        ("GET /requirements", "/requirements", buyer, {"limit": 50}),
        ("GET /shortages (dashboard)", "/shortages", buyer, {"status": "OPEN", "limit": 1}),
        (
            "GET /requisitions (dashboard to_issue)",
            "/requisitions",
            wh,
            {"to_issue": True, "limit": 1},
        ),
        ("GET /rfqs", "/rfqs", buyer, {"limit": 50}),
        ("GET /quotations", "/quotations", buyer, {"limit": 50}),
        ("GET /requirements/{id}/comparison", f"/requirements/{rid}/comparison", buyer, {}),
        (
            "GET /requirements/{id}/recommendations",
            f"/requirements/{rid}/recommendations",
            buyer,
            {},
        ),
        ("GET /purchase-orders", "/purchase-orders", buyer, {"limit": 50}),
        ("GET /receipts", "/receipts", wh, {"limit": 50}),
        ("GET /invoices", "/invoices", fin, {"limit": 50}),
        ("GET /suppliers", "/suppliers", buyer, {"limit": 50}),
        ("GET /suppliers/{id}", f"/suppliers/{sid}", buyer, {}),
        ("GET /suppliers/{id}/performance", f"/suppliers/{sid}/performance", buyer, {}),
        ("GET /supplier-ratings", "/supplier-ratings", buyer, {}),
        ("GET /reports/inventory", "/reports/inventory", director, {}),
        ("GET /reports/procurement", "/reports/procurement", director, {}),
        ("GET /reports/suppliers", "/reports/suppliers", director, {}),
        ("GET /reports/finance", "/reports/finance", director, {}),
        ("GET /reports/procurement.xlsx", "/reports/procurement.xlsx", director, {}),
    ]
    if inv:
        endpoints.append(("GET /invoices/{id}", f"/invoices/{inv[0]['id']}", fin, {}))

    results = []
    slowest_stmt: dict[str, tuple] = {}
    for name, url, h, params in endpoints:
        g(url, h, params=params)  # warm-up
        walls, counts, sqlt = [], [], []
        per_stmt: dict[str, list] = defaultdict(list)
        for _ in range(5):
            STATE["stmts"] = []
            STATE["on"] = True
            t0 = time.perf_counter()
            r = g(url, h, params=params)
            walls.append(time.perf_counter() - t0)
            STATE["on"] = False
            counts.append(len(STATE["stmts"]))
            sqlt.append(sum(s[0] for s in STATE["stmts"]))
            for d, stmt, p in STATE["stmts"]:
                per_stmt[stmt].append((d, p))
        repeated = max((len(v) / 5 for v in per_stmt.values()), default=0)
        top = max(per_stmt.items(), key=lambda kv: sum(x[0] for x in kv[1]), default=None)
        if top:
            slowest_stmt[name] = (top[0], top[1][0][1], sum(x[0] for x in top[1]) / 5)
        results.append(
            {
                "endpoint": name,
                "status": r.status_code,
                "response_kb": round(len(r.content) / 1024, 1),
                "wall_ms_median": round(statistics.median(walls) * 1000, 1),
                "sql_statements": int(statistics.median(counts)),
                "sql_ms_median": round(statistics.median(sqlt) * 1000, 1),
                "max_repeats_of_one_statement": int(repeated),
                "n_plus_one_suspect": repeated >= 10,
            }
        )
        print(
            f"{name:45s} {r.status_code} {results[-1]['wall_ms_median']:7.1f} ms  "
            f"{results[-1]['sql_statements']:4d} sql  {results[-1]['sql_ms_median']:6.1f} ms sql  "
            f"repeat×{int(repeated)}"
        )

    # EXPLAIN ANALYZE the costliest statement of the 3 slowest endpoints
    explains = []
    for row in sorted(results, key=lambda x: -x["wall_ms_median"])[:3]:
        stmt, params, ms = slowest_stmt.get(row["endpoint"], (None, None, 0))
        if not stmt or not stmt.lstrip().upper().startswith("SELECT"):
            continue
        with engine.connect() as conn:
            raw = conn.connection.dbapi_connection
            with raw.cursor() as cur:
                cur.execute("EXPLAIN (ANALYZE, BUFFERS) " + stmt, params)
                plan = [x[0] for x in cur.fetchall()]
            conn.execute(text("SELECT 1"))
        explains.append(
            {
                "endpoint": row["endpoint"],
                "statement": stmt[:1500],
                "statement_total_ms_per_request": round(ms * 1000, 1),
                "plan": plan[:40],
            }
        )
    with open(OUT, "w") as f:
        json.dump({"endpoints": results, "explain": explains}, f, indent=2, default=str)
    print("wrote", os.path.normpath(OUT))


if __name__ == "__main__":
    main()
