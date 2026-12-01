"""Turn Locust CSVs (evals/results/load_raw/) + the SQL profile into load_latest.json.

    .venv/bin/python -m evals.load.summarize [--env "local laptop"] [--notes "..."]

Output structure (evals/results/load_latest.json):
  meta        when, where (environment/hardware), dataset volume, server config
  scenarios   one entry per run: users, spawn rate, duration, aggregate RPS, latency
              percentiles (ms), request/failure counts, error %, verdict vs. the SLO
  endpoints   per-endpoint stats from the 50-user "load" run (the realistic steady state)
  failures    grouped failures across all runs (method, name, error, occurrences)
  breaking_point  lowest user count (smoke/capacity/load/stress runs) that breaches the SLO
                  (error >1 % or p95 >2000 ms); max_sustained_within_slo = best run inside it
  profile     per-request SQL statements/time and N+1 suspects (from profile_endpoints.py)
  slo         the thresholds used for verdicts
"""

import argparse
import csv
import glob
import json
import os
import platform
import re
from datetime import UTC, datetime

HERE = os.path.dirname(__file__)
RES = os.path.normpath(os.path.join(HERE, "..", "results"))
RAW = os.path.join(RES, "load_raw")
SLO = {"p95_ms": 2000, "error_rate_pct": 1.0}

SCENARIO_META = {  # users, spawn rate, duration, server workers
    "smoke": (5, 5, "1m", 4),
    "cap_15": (15, 5, "2m", 4),
    "cap_30": (30, 5, "2m", 4),
    "load": (50, 5, "5m", 4),
    "stress_100": (100, 20, "2m", 4),
    "stress_150": (150, 20, "2m", 4),
    "stress_200": (200, 20, "2m", 4),
    "stress_300": (300, 20, "2m", 4),
    "spike": (200, 100, "2m", 4),
    "single_w1_50": (50, 5, "2m", 1),
}


def num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def read_stats(name):
    path = os.path.join(RAW, f"{name}_stats.csv")
    if not os.path.exists(path):
        return None, []
    rows = list(csv.DictReader(open(path)))
    agg = next((r for r in rows if r["Name"] == "Aggregated"), None)
    return agg, [r for r in rows if r["Name"] != "Aggregated"]


def stat_row(r):
    reqs = int(r["Request Count"])
    fails = int(r["Failure Count"])
    return {
        "requests": reqs,
        "failures": fails,
        "error_rate_pct": round(100 * fails / reqs, 2) if reqs else 0.0,
        "rps": round(num(r["Requests/s"]) or 0, 1),
        "p50_ms": num(r["50%"]),
        "p95_ms": num(r["95%"]),
        "p99_ms": num(r["99%"]),
        "max_ms": round(num(r["Max Response Time"]) or 0),
        "avg_ms": round(num(r["Average Response Time"]) or 0, 1),
        "avg_size_bytes": round(num(r["Average Content Size"]) or 0),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--env", default="local laptop: API + Postgres + Locust on the same machine")
    ap.add_argument("--dataset", default="", help="JSON string describing data volume")
    ap.add_argument("--notes", default="")
    a = ap.parse_args()

    scenarios = []
    for name, (users, rate, dur, workers) in SCENARIO_META.items():
        agg, _ = read_stats(name)
        if not agg:
            continue
        s = {"name": name, "users": users, "spawn_rate": rate, "duration": dur}
        s["server_workers"] = workers
        s.update(stat_row(agg))
        s["meets_slo"] = (
            s["error_rate_pct"] <= SLO["error_rate_pct"] and (s["p95_ms"] or 0) <= SLO["p95_ms"]
        )
        scenarios.append(s)

    _, eps = read_stats("load")
    endpoints = sorted(
        ({"endpoint": r["Name"], "method": r["Type"], **stat_row(r)} for r in eps),
        key=lambda e: -(e["p95_ms"] or 0),
    )

    failures: dict[tuple, int] = {}
    for path in glob.glob(os.path.join(RAW, "*_failures.csv")):
        for r in csv.DictReader(open(path)):
            err = re.sub(r"\d{3,}", "N", r["Error"])[:200]
            key = (r["Method"], r["Name"], err)
            failures[key] = failures.get(key, 0) + int(r["Occurrences"])
    failures_list = [
        {"method": m, "name": n, "error": e, "occurrences": c}
        for (m, n, e), c in sorted(failures.items(), key=lambda kv: -kv[1])
    ]

    # steady-state runs on the multi-worker server, in order of users (spike/single excluded)
    stress = sorted(
        (
            s
            for s in scenarios
            if s["name"] in ("smoke", "load") or s["name"][:4] in ("cap_", "stre")
        ),
        key=lambda s: s["users"],
    )
    bp = next((s for s in stress if not s["meets_slo"]), None)
    breaking = (
        {
            "users": bp["users"],
            "scenario": bp["name"],
            "p95_ms": bp["p95_ms"],
            "error_rate_pct": bp["error_rate_pct"],
            "rps": bp["rps"],
        }
        if bp
        else {"users": None, "note": f"no breach up to {stress[-1]['users'] if stress else 0}"}
    )
    max_ok = max((s for s in stress if s["meets_slo"]), key=lambda s: s["rps"], default=None)

    profile = {}
    ppath = os.path.join(RES, "load_profile.json")
    if os.path.exists(ppath):
        profile = json.load(open(ppath))

    out = {
        "meta": {
            "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "environment": a.env,
            "host": platform.node() and "local",
            "cpu_count": os.cpu_count(),
            "python": platform.python_version(),
            "dataset": json.loads(a.dataset) if a.dataset else {},
            "server": "uvicorn, N worker processes, SQLAlchemy pool 5+10 per process",
            "client": "Locust, role-weighted users with 1–4 s think time",
            "notes": a.notes,
        },
        "slo": SLO,
        "scenarios": scenarios,
        "breaking_point": breaking,
        "max_sustained_within_slo": (
            {"users": max_ok["users"], "rps": max_ok["rps"], "p95_ms": max_ok["p95_ms"]}
            if max_ok
            else None
        ),
        "endpoints": endpoints,
        "failures": failures_list,
        "profile": profile,
    }
    path = os.path.join(RES, "load_latest.json")
    json.dump(out, open(path, "w"), indent=2)
    print("wrote", path)


if __name__ == "__main__":
    main()
