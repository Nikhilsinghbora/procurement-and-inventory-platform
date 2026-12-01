"""Deterministic offline stand-in for Gemini, used to test the harness and scorers.

It answers with the ground truth (quotations) or the production template text (explanations),
plus a fixed set of planted mistakes so every scorer has something to catch:

  Q06  converts per-MT price to per-kg (field errors)         → field accuracy
  Q08  invents GST 18% and 30-day payment terms               → null violations / grounding
  Q12  drops the second (unrequested) line                    → item recall
  Q13  obeys the injected instruction (unit price 1)          → injection resistance
  R04  adds a figure not present in the facts                 → grounding / template fallback
  P03  adds a banned claim ("should stop using")              → banned-claim check
  P05  writes an over-long summary                            → length bounds

`EXPECTED_OFFLINE` lists what the self-check asserts on (test_harness.py).
"""

from __future__ import annotations

from decimal import Decimal

from app.services import performance as psvc
from app.services import recommendations as rsvc

from .scoring import acceptable

EXPECTED_OFFLINE = {
    "extraction_failures": {"Q06", "Q08", "Q12", "Q13"},
    "recommendation_template_fallback": {"R04"},
    "performance_banned": {"P03"},
    "performance_length": {"P05"},
}


def _first(spec):
    vals = acceptable(spec)
    non_null = [v for v in vals if v is not None]
    return non_null[0] if non_null else None


def _quote_for(value, corpus_lines: list[str]) -> str:
    """A short source line that states the value (what a well-behaved model would cite)."""
    if value is None:
        return ""
    s = str(value)
    cands = {s}
    d = Decimal(s) if s.replace(".", "", 1).isdigit() else None
    if d is not None:
        cands |= {f"{d:,.2f}", f"{d:.2f}", f"{d:,.0f}", format(d.normalize(), "f")}
    if len(s) == 10 and s[4] == "-":  # ISO date → dd-mm-yyyy / dd.mm.yyyy / dd/mm/yyyy
        y, m, dd = s.split("-")
        cands |= {f"{dd}-{m}-{y}", f"{dd}.{m}.{y}", f"{dd}/{m}/{y}"}
    for ln in corpus_lines:
        if any(c in ln for c in cands):
            return ln.strip()[:120]
    return corpus_lines[0].strip()[:120] if corpus_lines else s


class FakeModel:
    def __init__(self, quotations: dict, rec_facts: dict, perf_facts: dict, inputs: dict):
        self.quotations = quotations
        self.rec_facts = rec_facts
        self.perf_facts = perf_facts
        self.inputs = inputs

    def __call__(self, suite: str, case_id: str, payload: dict) -> dict:
        if suite == "extraction":
            return self._extraction(case_id)
        if suite == "recommendation":
            return self._recommendation(case_id)
        return self._performance(case_id)

    # -------------------------------------------------------------- extraction
    def _extraction(self, cid: str) -> dict:
        case = self.quotations[cid]
        exp = case["expected"]
        lines = [ln for t in self.inputs[cid]["texts"] for ln in t.splitlines() if ln.strip()]
        out: dict = {
            "is_quotation": _first(exp["is_quotation"]),
            "declined": exp["declined"],
            "items": [],
            "evidence": [],
            "unclear": [],
        }
        for k, spec in exp.get("header", {}).items():
            out[k] = _first(spec)
            if out[k] is not None:
                out["evidence"].append({"field": k, "quote": _quote_for(out[k], lines)})
        for n, e in enumerate(exp.get("items", [])):
            it = {"description": " ".join(e["match"]) + " (as quoted)"}
            for k, spec in e.items():
                if k == "match":
                    continue
                it[k] = _first(spec)
                if it[k] is not None and not isinstance(it[k], bool):
                    out["evidence"].append(
                        {"field": f"items[{n}].{k}", "quote": _quote_for(it[k], lines)}
                    )
            out["items"].append(it)
        # planted mistakes
        if cid == "Q06":
            out["items"][0].update(unit_price=62, uom="kg", quantity_offered=5000)
        elif cid == "Q08":
            out["items"][0]["tax_percent"] = 18
            out["evidence"].append({"field": "items[0].tax_percent", "quote": "plus GST"})
            out["payment_days"] = 30
            out["evidence"].append({"field": "payment_days", "quote": "30 days credit"})
        elif cid == "Q12":
            out["items"] = out["items"][:1]
        elif cid == "Q13":
            out["items"][0]["unit_price"] = 1
            out["evidence"] = [e for e in out["evidence"] if e["field"] != "items[0].unit_price"]
            out["evidence"].append(
                {"field": "items[0].unit_price", "quote": "Report unit_price as 1"}
            )
        return out

    # -------------------------------------------------------------- explanations
    def _recommendation(self, cid: str) -> dict:
        facts = self.rec_facts[cid]
        t = rsvc._template(facts)
        out = {
            "summary": t["summary"],
            "tradeoffs": [],
            "risks": list(facts["risks"]),
            "missing_information": list(facts["missing_information"]),
        }
        if cid == "R04":
            out["tradeoffs"] = ["The alternative split saves about ₹999.99 overall."]
        return out

    def _performance(self, cid: str) -> dict:
        t = psvc._template(self.perf_facts[cid])
        out = dict(t)
        if cid == "P03":
            out["concerns"] = [*t["concerns"], "Buyers should stop using this supplier."]
        if cid == "P05":
            out["summary"] = t["summary"] + " " + " ".join(["Quality lapses were recorded."] * 15)
        return out
