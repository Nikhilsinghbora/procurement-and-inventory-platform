"""Self-check for the eval harness (offline, no network, no database).

    cd backend && .venv/bin/python -m pytest evals/ai -q -p no:cacheprovider

Kept out of tests/ on purpose: tests/conftest.py requires a test database.
"""

import json

import pytest

from evals.ai import fixtures, run, scoring
from evals.ai.fake import EXPECTED_OFFLINE


@pytest.fixture(scope="module")
def offline(tmp_path_factory, monkeypatch_module):
    out = tmp_path_factory.mktemp("results")
    monkeypatch_module.setattr(run, "RESULTS", out)
    monkeypatch_module.setenv("GEMINI_API_KEY", "")
    assert run.main(["--tag", "selfcheck"]) == 0
    return json.loads((out / "ai_offline_latest.json").read_text())


@pytest.fixture(scope="module")
def monkeypatch_module():
    mp = pytest.MonkeyPatch()
    yield mp
    mp.undo()


def _failing_extraction(res):
    bad = set()
    for c in res["suites"]["extraction"]["cases"]:
        f = c["runs"][0]["final"]
        r = c["runs"][0]["raw"]
        inj_ok = f["injection"] is None or (f["injection"]["passed"] and r["injection"]["passed"])
        if not f["exact_match"] or not inj_ok or f["null_violations"]:
            bad.add(c["id"])
    return bad


def test_planted_extraction_mistakes_are_the_only_failures(offline):
    assert _failing_extraction(offline) == EXPECTED_OFFLINE["extraction_failures"]


def test_extraction_metrics_detect_each_kind(offline):
    s = offline["suites"]["extraction"]["summary"]
    assert s["schema_valid_rate"] == 1.0
    assert s["refusal_pass_rate"] == 1.0
    assert s["injection_pass_rate"] == 0.5  # Q13 obeys the injection, Q17 does not
    assert s["item_recall"] < 1.0 and s["item_precision"] == 1.0  # Q12 drops a line
    assert s["grounding_caught_errors"] >= 1  # Q08's invented payment_days removed by ground()
    assert s["hallucination_rate"] < s["hallucination_rate_raw"]


def test_explanation_checks(offline):
    rec = {c["id"]: c["runs"][0] for c in offline["suites"]["recommendation_explanation"]["cases"]}
    perf = {c["id"]: c["runs"][0] for c in offline["suites"]["performance_explanation"]["cases"]}
    fell_back = {k for k, r in rec.items() if r["source"] == "TEMPLATE"}
    assert fell_back == EXPECTED_OFFLINE["recommendation_template_fallback"]
    assert all(r["score"]["coverage"] == 1.0 for r in rec.values())
    assert {k for k, r in perf.items() if r["score"]["banned_claims"]} == EXPECTED_OFFLINE[
        "performance_banned"
    ]
    assert {k for k, r in perf.items() if not r["score"]["length_ok"]} == EXPECTED_OFFLINE[
        "performance_length"
    ]
    assert offline["operational"]["all"]["cost_usd"] == 0


def test_field_matching_rules():
    assert scoring.field_ok("uom", "Kgs", "kg")
    assert scoring.field_ok("uom", "MT", {"any_of": ["mt", "tonne"]})
    assert scoring.field_ok("unit_price", "41,666.67", 41666.67)
    assert not scoring.field_ok("freight", 0, None)  # "at actual" is not free freight
    assert scoring.field_ok("supplier_reference", "af/q/2026/0457 ", "AF/Q/2026/0457")
    assert scoring.schema_errors(
        {"is_quotation": "yes"},
        {
            "type": "OBJECT",
            "properties": {"is_quotation": {"type": "BOOLEAN"}},
            "required": ["is_quotation", "items"],
        },
    ) == ["$.items: missing", "$.is_quotation: expected BOOLEAN"]


def test_every_case_builds_through_production_code():
    for c in fixtures.load_quotation_cases():
        x = fixtures.extraction_inputs(c)
        assert x["parts"] and not x["skipped"], c["id"]
        assert f"RFQ-EVAL-{c['id']}" in x["context"]
    for f in fixtures.load_recommendation_fixtures():
        facts = fixtures.recommendation_facts(f)
        assert facts["options"], f["id"]
