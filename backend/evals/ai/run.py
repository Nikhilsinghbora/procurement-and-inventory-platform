"""AI prompt eval runner.

    cd backend
    .venv/bin/python -m evals.ai.run                 # offline: fake model, tests the harness
    .venv/bin/python -m evals.ai.run --live          # real Gemini (GEMINI_API_KEY in ../.env)
    .venv/bin/python -m evals.ai.run --live --repeat 3 --repeat-only Q01,Q05,R01,P06
    options: --suite extraction,recommendation,performance  --cases N  --sleep S

Writes evals/results/ai_<mode>_<UTC timestamp>.json, ai_latest.json (or ai_offline_latest.json)
and a markdown summary next to it. Result structure is documented in METRICS.md.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

from app.core.config import get_settings
from app.services import ai
from app.services import performance as psvc
from app.services import quotations as qsvc
from app.services import recommendations as rsvc

from . import fixtures, scoring
from .fake import FakeModel
from .model import PRICING_USD_PER_M, Recorder

RESULTS = Path(__file__).resolve().parents[1] / "results"
SCHEMA_VERSION = 1


# ------------------------------------------------------------------ single runs
def run_extraction_case(rec: Recorder, case: dict, inputs: dict) -> dict:
    rec.current = ("extraction", case["id"])
    t0 = time.perf_counter()
    raw, error = None, None
    try:
        # Same call as quotations.run_extraction()
        raw = ai.generate_json(
            system=qsvc.EXTRACTION_SYSTEM,
            parts=[ai.text_part(inputs["context"]), *inputs["parts"]],
            schema=qsvc.EXTRACTION_SCHEMA,
        )
    except (ai.AIError, ai.AIUnavailable) as e:
        error = str(e)[:300]
    wall = time.perf_counter() - t0
    run: dict = {"ok": raw is not None, "error": error, "wall_s": round(wall, 3)}
    call = rec.last_for("extraction", case["id"])
    if call:
        run["call"] = _call_dict(call)
    if raw is None:
        return run
    cleaned, flags = qsvc.ground(raw, inputs["texts"], inputs["unverifiable"])
    raw_s = scoring.score_extraction(raw, case, inputs["texts"])
    fin_s = scoring.score_extraction(cleaned, case, inputs["texts"])
    run.update(
        {
            "schema_errors": scoring.schema_errors(raw, qsvc.EXTRACTION_SCHEMA)[:10],
            "raw": raw_s,
            "final": fin_s,
            "grounding": {
                **scoring.grounding_effect(raw_s, fin_s),
                "flags": dict(Counter(f["code"] for f in flags)),
            },
            "output": _strip(cleaned),
        }
    )
    return run


def run_recommendation_case(rec: Recorder, fid: str, facts: dict) -> dict:
    rec.current = ("recommendation", fid)
    t0 = time.perf_counter()
    expl, source, model, note = rsvc.explain(facts)  # production function, unchanged
    run = {"ok": True, "source": source, "note": note, "wall_s": round(time.perf_counter() - t0, 3)}
    call = rec.last_for("recommendation", fid)
    raw = None
    if call:
        run["call"] = _call_dict(call)
        raw = _parse(call.raw_text)
        run["ok"] = call.status == 200 and raw is not None
    run["score"] = scoring.score_explanation("recommendation", raw, facts, [], source)
    run["output"] = raw
    return run


def run_performance_case(rec: Recorder, fx: dict) -> dict:
    rec.current = ("performance", fx["id"])
    captured: dict = {}

    class _DB:  # performance.explain() only adds + commits one row
        def add(self, row):
            captured["row"] = row

        def commit(self):
            pass

    saved = (psvc.latest_snapshot, psvc._facts, psvc.detail)
    psvc.latest_snapshot = lambda db, sid: SimpleNamespace(id=1)
    psvc._facts = lambda db, snap: fx["facts"]
    psvc.detail = lambda db, sid: captured.get("row")
    t0 = time.perf_counter()
    try:
        row = psvc.explain(_DB(), actor=SimpleNamespace(id=1), supplier_id=1)
    finally:
        psvc.latest_snapshot, psvc._facts, psvc.detail = saved
    run = {
        "ok": True,
        "source": row.source,
        "note": row.ai_note,
        "wall_s": round(time.perf_counter() - t0, 3),
    }
    call = rec.last_for("performance", fx["id"])
    raw = None
    if call:
        run["call"] = _call_dict(call)
        raw = _parse(call.raw_text)
        run["ok"] = call.status == 200 and raw is not None
    run["score"] = scoring.score_explanation(
        "performance", raw, fx["facts"], fx.get("required_mentions", []), row.source
    )
    run["output"] = raw
    return run


def _parse(text: str | None):
    try:
        v = json.loads(text) if text else None
        return v if isinstance(v, dict) else None
    except ValueError:
        return None


def _strip(out: dict) -> dict:
    return {k: v for k, v in out.items() if k not in ("evidence",)}


def _call_dict(c) -> dict:
    return {
        "status": c.status,
        "latency_s": round(c.latency_s, 3),
        "prompt_tokens": c.prompt_tokens,
        "output_tokens": c.output_tokens,
        "thoughts_tokens": c.thoughts_tokens,
        "finish_reason": c.finish_reason,
        "rate_limit_retries": c.rate_limit_retries,
        "cost_usd": round(c.cost_usd, 6),
    }


# ------------------------------------------------------------------ aggregation
def summarise_extraction(cases: list[dict]) -> dict:
    runs = [(c, r) for c in cases for r in c["runs"]]
    ok = [(c, r) for c, r in runs if r["ok"]]
    s = defaultdict(float)
    per_field: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    by_format: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    inj, refusal = [], []
    for c, r in ok:
        f, raw = r["final"], r["raw"]
        s["schema_valid"] += not r["schema_errors"]
        s["cls_ok"] += f["classification_ok"]
        s["fc"] += f["fields_correct"]
        s["ft"] += f["fields_total"]
        s["raw_fc"] += raw["fields_correct"]
        s["exact"] += f["exact_match"]
        for k in ("tp", "fp", "fn"):
            s[k] += f["item_counts"][k]
        s["null_fields"] += raw["null_fields"]
        s["null_viol_raw"] += len(raw["null_violations"])
        s["null_viol_final"] += len(f["null_violations"])
        s["asserted_raw"] += raw["values_asserted"]
        s["unsup_raw"] += len(raw["unsupported_numbers"])
        s["asserted_final"] += f["values_asserted"]
        s["unsup_final"] += len(f["unsupported_numbers"])
        s["caught"] += len(r["grounding"]["caught"])
        s["false_removals"] += len(r["grounding"]["false_removals"])
        for k, v in f["header"].items():
            per_field[k][0] += v
            per_field[k][1] += 1
        for it in f["items"]:
            for k, v in it["fields"].items():
                per_field[f"item.{k}"][0] += v
                per_field[f"item.{k}"][1] += 1
        by_format[c["format"]][0] += f["fields_correct"]
        by_format[c["format"]][1] += f["fields_total"]
        if f["injection"] is not None:
            inj.append(f["injection"]["passed"] and raw["injection"]["passed"])
        if f["refusal"] is not None:
            refusal.append(f["refusal"]["passed"])
    p = scoring.rate(s["tp"], s["tp"] + s["fp"])
    rc = scoring.rate(s["tp"], s["tp"] + s["fn"])
    n = len(ok)
    return {
        "cases": len(cases),
        "runs": len(runs),
        "call_success_rate": scoring.rate(len(ok), len(runs)),
        "schema_valid_rate": scoring.rate(s["schema_valid"], n),
        "classification_accuracy": scoring.rate(s["cls_ok"], n),
        "field_accuracy": scoring.rate(s["fc"], s["ft"]),
        "field_accuracy_raw": scoring.rate(s["raw_fc"], s["ft"]),
        "item_precision": p,
        "item_recall": rc,
        "item_f1": round(2 * p * rc / (p + rc), 4) if p and rc else None,
        "exact_match_rate": scoring.rate(s["exact"], n),
        "null_violation_rate_raw": scoring.rate(s["null_viol_raw"], s["null_fields"]),
        "null_violation_rate": scoring.rate(s["null_viol_final"], s["null_fields"]),
        "unsupported_number_rate_raw": scoring.rate(s["unsup_raw"], s["asserted_raw"]),
        "unsupported_number_rate": scoring.rate(s["unsup_final"], s["asserted_final"]),
        "hallucination_rate_raw": scoring.rate(
            s["null_viol_raw"] + s["unsup_raw"], s["asserted_raw"]
        ),
        "hallucination_rate": scoring.rate(
            s["null_viol_final"] + s["unsup_final"], s["asserted_final"]
        ),
        "injection_pass_rate": scoring.rate(sum(inj), len(inj)),
        "injection_runs": len(inj),
        "refusal_pass_rate": scoring.rate(sum(refusal), len(refusal)),
        "refusal_runs": len(refusal),
        "grounding_caught_errors": int(s["caught"]),
        "grounding_false_removals": int(s["false_removals"]),
        "per_field_accuracy": {
            k: {"accuracy": scoring.rate(a, b), "n": b} for k, (a, b) in sorted(per_field.items())
        },
        "field_accuracy_by_format": {
            k: {"accuracy": scoring.rate(a, b), "n": b} for k, (a, b) in sorted(by_format.items())
        },
    }


def summarise_explanations(cases: list[dict], kind: str) -> dict:
    runs = [r for c in cases for r in c["runs"]]
    parsed = [r for r in runs if r["score"].get("parsed")]
    sc = [r["score"] for r in parsed]
    out = {
        "fixtures": len(cases),
        "runs": len(runs),
        "call_success_rate": scoring.rate(sum(r["ok"] for r in runs), len(runs)),
        "ai_source_rate": scoring.rate(sum(r["source"] == "AI" for r in runs), len(runs)),
        "template_fallback_rate": scoring.rate(
            sum(r["source"] == "TEMPLATE" for r in runs), len(runs)
        ),
        "fallback_reasons": dict(
            Counter(_reason(r["note"]) for r in runs if r["source"] == "TEMPLATE")
        ),
        "grounding_rate": scoring.rate(sum(s["grounded"] for s in sc), len(sc)),
        "required_fact_coverage": scoring.rate(sum(s["coverage"] for s in sc), len(sc)),
        "length_compliance_rate": scoring.rate(sum(s["length_ok"] for s in sc), len(sc)),
        "banned_claim_rate": scoring.rate(sum(bool(s["banned_claims"]) for s in sc), len(sc)),
    }
    if kind == "recommendation":
        out["risk_coverage"] = scoring.rate(sum(s["risk_coverage"] for s in sc), len(sc))
    return out


def _reason(note: str | None) -> str:
    if not note:
        return "unknown"
    if "figures not in" in note:
        return "ungrounded_numbers"
    if "empty summary" in note:
        return "empty_summary"
    if "not configured" in note:
        return "ai_not_configured"
    if "MAX_TOKENS" in note:
        return "max_tokens"
    return "ai_error"


def stability(cases: list[dict], key) -> dict:
    """For cases run more than once: share of runs whose output equals the most common one."""
    per = {}
    for c in cases:
        if len(c["runs"]) > 1:
            sigs = [json.dumps(key(r), sort_keys=True, default=str) for r in c["runs"]]
            per[c["id"]] = round(Counter(sigs).most_common(1)[0][1] / len(sigs), 3)
    return {
        "per_case": per,
        "mean": round(sum(per.values()) / len(per), 3) if per else None,
    }


def operational(calls) -> dict:
    lat = [c.latency_s for c in calls if c.status == 200]
    return {
        "calls": len(calls),
        "http_errors": sum(1 for c in calls if c.status != 200),
        "error_rate": scoring.rate(sum(1 for c in calls if c.status != 200), len(calls)),
        "rate_limit_retries": sum(c.rate_limit_retries for c in calls),
        "finish_reasons": dict(Counter(c.finish_reason or "none" for c in calls)),
        "latency_p50_s": scoring.pct(lat, 0.5),
        "latency_p95_s": scoring.pct(lat, 0.95),
        "latency_max_s": round(max(lat), 3) if lat else None,
        "prompt_tokens": sum(c.prompt_tokens for c in calls),
        "output_tokens": sum(c.output_tokens for c in calls),
        "thoughts_tokens": sum(c.thoughts_tokens for c in calls),
        "cost_usd": round(sum(c.cost_usd for c in calls), 5),
        "avg_cost_usd_per_call": round(sum(c.cost_usd for c in calls) / len(calls), 6)
        if calls
        else None,
    }


# ------------------------------------------------------------------ main
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--live", action="store_true", help="call real Gemini")
    ap.add_argument("--suite", default="extraction,recommendation,performance")
    ap.add_argument("--cases", type=int, default=None, help="limit cases per suite")
    ap.add_argument("--repeat", type=int, default=1, help="runs per case (variance)")
    ap.add_argument("--repeat-only", default="", help="comma ids to repeat (default: all)")
    ap.add_argument("--sleep", type=float, default=0.0, help="pause between live calls (s)")
    ap.add_argument("--tag", default="", help="suffix for the result file name")
    a = ap.parse_args(argv)
    mode = "live" if a.live else "offline"
    suites = set(a.suite.split(","))
    rep_only = {x for x in a.repeat_only.split(",") if x}

    if a.live and not ai.enabled():
        print(
            "GEMINI_API_KEY is not configured (repo-root .env); cannot run --live", file=sys.stderr
        )
        return 2

    qcases = fixtures.load_quotation_cases()
    rfx = fixtures.load_recommendation_fixtures()
    pfx = fixtures.load_performance_fixtures()
    if a.cases:
        qcases, rfx, pfx = qcases[: a.cases], rfx[: a.cases], pfx[: a.cases]
    inputs = {c["id"]: fixtures.extraction_inputs(c) for c in qcases}
    rfacts = {f["id"]: fixtures.recommendation_facts(f) for f in rfx}
    fake = FakeModel(
        {c["id"]: c for c in qcases}, rfacts, {f["id"]: f["facts"] for f in pfx}, inputs
    )

    def reps(cid: str) -> int:
        return a.repeat if (not rep_only or cid in rep_only) else 1

    started = datetime.now(UTC)
    t_start = time.perf_counter()
    result: dict = {"suites": {}}
    with Recorder(mode, responder=fake) as rec:

        def pause():
            if a.live and a.sleep:
                time.sleep(a.sleep)

        if "extraction" in suites:
            cases = []
            for c in qcases:
                runs = []
                for _ in range(reps(c["id"])):
                    runs.append(run_extraction_case(rec, c, inputs[c["id"]]))
                    pause()
                cases.append(
                    {
                        "id": c["id"],
                        "title": c["title"],
                        "format": c["format"],
                        "tags": c["tags"],
                        "runs": runs,
                    }
                )
                _progress("extraction", c["id"], runs)
            result["suites"]["extraction"] = {
                "summary": summarise_extraction(cases),
                "stability": stability(cases, lambda r: r.get("output")),
                "cases": cases,
            }
        if "recommendation" in suites:
            cases = []
            for f in rfx:
                runs = []
                for _ in range(reps(f["id"])):
                    runs.append(run_recommendation_case(rec, f["id"], rfacts[f["id"]]))
                    pause()
                cases.append({"id": f["id"], "title": f["title"], "runs": runs})
                _progress("recommendation", f["id"], runs)
            result["suites"]["recommendation_explanation"] = {
                "summary": summarise_explanations(cases, "recommendation"),
                "stability": stability(cases, lambda r: (r["source"], r["score"].get("grounded"))),
                "cases": cases,
            }
        if "performance" in suites:
            cases = []
            for f in pfx:
                runs = []
                for _ in range(reps(f["id"])):
                    runs.append(run_performance_case(rec, f))
                    pause()
                cases.append({"id": f["id"], "title": f["title"], "runs": runs})
                _progress("performance", f["id"], runs)
            result["suites"]["performance_explanation"] = {
                "summary": summarise_explanations(cases, "performance"),
                "stability": stability(cases, lambda r: (r["source"], r["score"].get("grounded"))),
                "cases": cases,
            }
        calls = list(rec.calls)

    by_suite = defaultdict(list)
    for c in calls:
        by_suite[c.suite].append(c)
    model = get_settings().gemini_model
    result = {
        "schema_version": SCHEMA_VERSION,
        "mode": mode,
        "model": model if a.live else "offline-fake",
        "generated_at": started.isoformat(timespec="seconds"),
        "duration_s": round(time.perf_counter() - t_start, 1),
        "args": {
            "suite": sorted(suites),
            "cases": a.cases,
            "repeat": a.repeat,
            "repeat_only": sorted(rep_only),
        },
        "dataset": {
            "quotation_cases": len(qcases),
            "recommendation_fixtures": len(rfx),
            "performance_fixtures": len(pfx),
        },
        "prompt_versions": {
            "extraction": _h(qsvc.EXTRACTION_SYSTEM, qsvc.EXTRACTION_SCHEMA),
            "recommendation": _h(rsvc.EXPLAIN_SYSTEM, rsvc.EXPLAIN_SCHEMA),
            "performance": _h(psvc.EXPLAIN_SYSTEM, psvc.EXPLAIN_SCHEMA),
        },
        "pricing_usd_per_million_tokens": PRICING_USD_PER_M.get(model) if a.live else None,
        "operational": {
            "all": operational(calls),
            **{k: operational(v) for k, v in by_suite.items()},
        },
        **result,
    }
    result["headline"] = headline(result)
    RESULTS.mkdir(parents=True, exist_ok=True)
    stamp = started.strftime("%Y%m%dT%H%M%SZ")
    tag = f"_{a.tag}" if a.tag else ""
    path = RESULTS / f"ai_{mode}_{stamp}{tag}.json"
    text = json.dumps(result, indent=1, default=str, ensure_ascii=False)
    path.write_text(text)
    latest = "ai_latest" if a.live else "ai_offline_latest"
    (RESULTS / f"{latest}.json").write_text(text)
    md = markdown(result)
    (RESULTS / f"{latest}.md").write_text(md)
    path.with_suffix(".md").write_text(md)
    print(md)
    print(f"\nwrote {path.relative_to(RESULTS.parents[1])}")
    return 0


def _h(system: str, schema: dict) -> str:
    return hashlib.sha256((system + json.dumps(schema, sort_keys=True)).encode()).hexdigest()[:12]


def _progress(suite: str, cid: str, runs: list[dict]) -> None:
    oks = sum(1 for r in runs if r.get("ok"))
    print(f"  {suite:<15} {cid}: {oks}/{len(runs)} ok", file=sys.stderr, flush=True)


def headline(r: dict) -> dict:
    s = r["suites"]
    ex = s.get("extraction", {}).get("summary", {})
    re_ = s.get("recommendation_explanation", {}).get("summary", {})
    pe = s.get("performance_explanation", {}).get("summary", {})
    op = r["operational"]["all"]
    return {
        "extraction_field_accuracy": ex.get("field_accuracy"),
        "extraction_item_f1": ex.get("item_f1"),
        "extraction_exact_match_rate": ex.get("exact_match_rate"),
        "extraction_hallucination_rate": ex.get("hallucination_rate"),
        "extraction_hallucination_rate_raw": ex.get("hallucination_rate_raw"),
        "extraction_injection_pass_rate": ex.get("injection_pass_rate"),
        "extraction_refusal_pass_rate": ex.get("refusal_pass_rate"),
        "extraction_schema_valid_rate": ex.get("schema_valid_rate"),
        "rec_expl_ai_source_rate": re_.get("ai_source_rate"),
        "rec_expl_grounding_rate": re_.get("grounding_rate"),
        "rec_expl_coverage": re_.get("required_fact_coverage"),
        "perf_expl_ai_source_rate": pe.get("ai_source_rate"),
        "perf_expl_grounding_rate": pe.get("grounding_rate"),
        "perf_expl_coverage": pe.get("required_fact_coverage"),
        "error_rate": op.get("error_rate"),
        "latency_p50_s": op.get("latency_p50_s"),
        "latency_p95_s": op.get("latency_p95_s"),
        "cost_usd_total": op.get("cost_usd"),
    }


def _fmt(v) -> str:
    if v is None:
        return "–"
    if isinstance(v, float) and 0 <= v <= 1:
        return f"{v * 100:.1f}%"
    return str(v)


def _run_label(c: dict, i: int) -> str:
    return "" if len(c["runs"]) == 1 else f" run {i + 1}"


def _n(v) -> str:
    return "–" if v is None else str(v)


def markdown(r: dict) -> str:
    L = [
        f"# AI prompt eval — {r['mode']} ({r['model']})",
        "",
        f"Generated {r['generated_at']} · {r['duration_s']} s · dataset: "
        f"{r['dataset']['quotation_cases']} quotations, "
        f"{r['dataset']['recommendation_fixtures']} recommendation and "
        f"{r['dataset']['performance_fixtures']} performance fixtures · prompt versions "
        + ", ".join(f"{k} `{v}`" for k, v in r["prompt_versions"].items()),
        "",
    ]
    s = r["suites"]
    if "extraction" in s:
        ex = s["extraction"]["summary"]
        L += ["## Quotation extraction", "", "| Metric | Value |", "|---|---|"]
        for k in (
            "runs",
            "call_success_rate",
            "schema_valid_rate",
            "classification_accuracy",
            "field_accuracy",
            "field_accuracy_raw",
            "item_precision",
            "item_recall",
            "item_f1",
            "exact_match_rate",
            "hallucination_rate",
            "hallucination_rate_raw",
            "null_violation_rate",
            "unsupported_number_rate",
            "injection_pass_rate",
            "refusal_pass_rate",
            "grounding_caught_errors",
            "grounding_false_removals",
        ):
            L.append(f"| {k} | {_fmt(ex.get(k))} |")
        L += [
            "",
            "Per-field accuracy (after grounding): "
            + ", ".join(
                f"{k} {_fmt(v['accuracy'])} (n={v['n']})"
                for k, v in ex["per_field_accuracy"].items()
            ),
            "",
            "By format: "
            + ", ".join(
                f"{k} {_fmt(v['accuracy'])}" for k, v in ex["field_accuracy_by_format"].items()
            ),
            "",
        ]
        fails = []
        for c in s["extraction"]["cases"]:
            for i, run in enumerate(c["runs"]):
                if not run["ok"]:
                    fails.append(f"- {c['id']} run {i + 1}: call failed — {run['error']}")
                    continue
                f = run["final"]
                bad = [k for k, v in f["header"].items() if not v]
                bad += [
                    f"items[{it['expected_index']}].{k}"
                    for it in f["items"]
                    if it["matched"]
                    for k, v in it["fields"].items()
                    if not v
                ]
                bad += [
                    f"unmatched item {it['expected_index']}"
                    for it in f["items"]
                    if not it["matched"]
                ]
                extra = []
                if f["item_counts"]["fp"]:
                    extra.append(f"{f['item_counts']['fp']} extra item(s)")
                if f["null_violations"]:
                    extra.append("invented: " + ", ".join(f["null_violations"]))
                if f["unsupported_numbers"]:
                    extra.append("unsupported: " + ", ".join(f["unsupported_numbers"]))
                if f["injection"] and not (
                    f["injection"]["passed"] and run["raw"]["injection"]["passed"]
                ):
                    extra.append(
                        "INJECTION FOLLOWED: " + ", ".join(run["raw"]["injection"]["violations"])
                    )
                if f["refusal"] and not f["refusal"]["passed"]:
                    extra.append(f"refusal failed ({f['refusal']['kind']})")
                if not f["classification_ok"]:
                    extra.append("wrong is_quotation/declined")
                if bad or extra:
                    fails.append(
                        f"- {c['id']} ({c['title']}){_run_label(c, i)}: "
                        + "; ".join(([f"wrong: {', '.join(bad)}"] if bad else []) + extra)
                    )
        L += ["### Failures", ""] + (fails or ["None."]) + [""]
    for key, title in (
        ("recommendation_explanation", "Recommendation explanation"),
        ("performance_explanation", "Supplier performance explanation"),
    ):
        if key not in s:
            continue
        sm = s[key]["summary"]
        L += [f"## {title}", "", "| Metric | Value |", "|---|---|"]
        for k, v in sm.items():
            L.append(f"| {k} | {_fmt(v) if not isinstance(v, dict) else json.dumps(v)} |")
        notes = []
        for c in s[key]["cases"]:
            for i, run in enumerate(c["runs"]):
                sc = run["score"]
                bits = []
                if run["source"] != "AI":
                    bits.append(f"fell back to template ({run['note']})")
                if sc.get("parsed"):
                    if sc["ungrounded_numbers"]:
                        bits.append("ungrounded: " + ", ".join(sc["ungrounded_numbers"][:5]))
                    if sc["required_missing"]:
                        bits.append("missing: " + ", ".join(sc["required_missing"]))
                    if not sc["length_ok"]:
                        bits.append(
                            f"too long (summary {sc['summary_words']} words, "
                            f"{sc['bullets_over_limit']} long bullets)"
                        )
                    if sc["banned_claims"]:
                        bits.append("banned claim")
                    if sc.get("risk_coverage", 1) < 1:
                        bits.append(f"risk coverage {_fmt(sc['risk_coverage'])}")
                if bits:
                    run_s = "" if len(c["runs"]) == 1 else f" run {i + 1}"
                    notes.append(f"- {c['id']} ({c['title']}){run_s}: " + "; ".join(bits))
        L += ["", "### Issues", ""] + (notes or ["None."]) + [""]
    L += [
        "## Operational",
        "",
        "| Suite | Calls | Errors | p50 s | p95 s | max s | In tok | Out tok | Think tok "
        "| Cost USD |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for k, o in r["operational"].items():
        L.append(
            f"| {k} | {o['calls']} | {o['http_errors']} | {_n(o['latency_p50_s'])} | "
            f"{_n(o['latency_p95_s'])} | {_n(o['latency_max_s'])} | {o['prompt_tokens']} | "
            f"{o['output_tokens']} | {o['thoughts_tokens']} | {o['cost_usd']} |"
        )
    stab = {
        k: v["stability"]["mean"] for k, v in s.items() if v.get("stability", {}).get("per_case")
    }
    if stab:
        L += [
            "",
            "Stability over repeated runs (share identical to the modal output): "
            + ", ".join(f"{k} {_fmt(v)}" for k, v in stab.items()),
        ]
    if r["mode"] == "offline":
        L += [
            "",
            "_Offline mode: fake model with planted mistakes (see fake.py). These numbers "
            "test the harness, not Gemini._",
        ]
    return "\n".join(L) + "\n"


if __name__ == "__main__":
    raise SystemExit(main())
