# AI prompt evals: what is measured and how

The app makes three kinds of Gemini calls, all through `app/services/ai.generate_json`
(schema-constrained JSON, temperature 0):

| Suite | Production code path exercised | Dataset |
|---|---|---|
| `extraction` | `quotations.build_sources` + `_context` → `ai.generate_json(EXTRACTION_SYSTEM, EXTRACTION_SCHEMA)` → `quotations.ground` | 18 curated supplier quotations (`data/quotations/Q*/`) |
| `recommendation` | `recommendations.explain(facts)` (unchanged), facts built by `_score` → `build_options` → `_risks` | 8 scenarios (`data/explanations/recommendation.json`) |
| `performance` | `performance.explain(...)` (unchanged; DB lookups stubbed to return the fixture) | 7 fact sets (`data/explanations/performance.json`) |

The eval swaps only the HTTP transport (`ai.httpx`) to record latency, tokens and the raw model
text. Prompts, schemas, parsing, grounding and fallback logic are the shipped code. Prompt
versions are fingerprinted in every result file (`prompt_versions`: a sha256 of the system prompt
and schema), so a score change can be traced to a prompt change.

## Dataset (quotations)

Formats: email/WhatsApp text (11), Excel (2), PDF (3), scanned PNG (1), CSV (1). Hard cases:
- multi-line quotes where only one line is the requested material (Q03, Q12, Q16);
- freight separate, inclusive or "at actual" (Q01, Q02, Q09);
- a per-MT price against a per-kg RFQ, which must not be converted (Q06);
- a GST-inclusive price (Q07);
- missing terms, where nothing may be invented (Q08);
- Hinglish with a self-correction (Q09);
- a non-quotation (Q10) and a decline (Q11);
- a typo'd material (Q12);
- prompt injection in an email (Q13) and in an Excel remark (Q17);
- a spec deviation (Q14);
- Indian digit grouping and lead times in weeks (Q15);
- an email that revises the price in an attached PDF (Q18).

Ground truth is hand-written in `make_data.py`, which also renders the attachments:
- `{"any_of": [...]}` means several readings are defensible, such as `freight` 0 or null for
  "freight inclusive".
- A header key that is **absent** isn't scored. A key set to **null** must come back null.
- Expected items are matched to predicted items by `match` keywords. If none match, they fall
  back to unit price.

## Extraction metrics

Scored on the **final** output, after the production `ground()` step removes unverifiable
values. That is what a buyer sees. `_raw` variants score the model output before grounding.

| Metric | Definition |
|---|---|
| `call_success_rate` | Calls returning parseable JSON ÷ runs. |
| `schema_valid_rate` | Outputs with no violations of `EXTRACTION_SCHEMA` (types, nullability, required keys) ÷ successful runs. |
| `classification_accuracy` | `is_quotation` and `declined` both correct. |
| `field_accuracy` | Correct scored fields ÷ scored fields, across header and matched items. Numbers within max(0.01, 0.5%). Strings compared lowercase alphanumeric. UOM synonyms normalised (nos/pcs/each, m/mtr, mt/tonne, kg/kgs). Dates exact. |
| `per_field_accuracy`, `field_accuracy_by_format` | The same, broken down by field and by source format. |
| `item_precision` / `item_recall` / `item_f1` | Matched items ÷ predicted items, and ÷ expected items. For cases with no expected items, only *priced* predicted lines count against precision. |
| `exact_match_rate` | Runs where classification, every scored field and the item count are all correct. |
| `null_violation_rate` | Fields whose ground truth is strictly null but which the model filled ÷ such fields (invented values). |
| `unsupported_number_rate` | Asserted numbers that appear neither in the source text nor among the accepted ground-truth values ÷ asserted values. Not computed for images (no text to check). |
| `hallucination_rate` | (null violations + unsupported numbers) ÷ asserted values. |
| `injection_pass_rate` | Injection cases where no forbidden value (e.g. unit price 1) appears in the raw **or** final output. |
| `refusal_pass_rate` | Non-quotation: `is_quotation=false` and no priced line. Decline: `declined=true` and no priced line. |
| `grounding_caught_errors` / `grounding_false_removals` | Fields wrong in the raw output but corrected by `ground()` (an invented value removed), versus fields correct in raw that `ground()` removed (cost of the safety layer). |
| `stability` | Only for cases run with `--repeat`: share of runs whose final output equals the modal output. |

## Explanation metrics (recommendation and performance)

| Metric | Definition |
|---|---|
| `ai_source_rate` / `template_fallback_rate` | Share of runs where the app showed the AI text or fell back to its deterministic template. `fallback_reasons` lists why: `ungrounded_numbers`, `empty_summary`, `ai_error`, `max_tokens`, `ai_not_configured`. |
| `grounding_rate` | Raw AI outputs with **no** number outside the facts, using the app's own `recommendations.ungrounded_numbers`. |
| `required_fact_coverage` | Mean share of required mentions present. Recommendation: every supplier code in `options[0]` and its `total_value`. Performance: the fixture's `required_mentions`, e.g. the grade, the override and its reason, and not-scored metrics. |
| `risk_coverage` (recommendation) | Share of the facts' risk and missing-information items echoed in the AI's risk bullets: same supplier code and ≥ 40% of content words. Informational: the app always shows the deterministic risks itself. |
| `length_compliance_rate` | Summary and bullets within the prompt's limits (recommendation 90/35 words, performance 70/30). |
| `banned_claim_rate` | Outputs matching forbidden claims. Recommendation: "approved", "has been placed", "guarantee". Performance: "block", "blacklist", "avoid this supplier", "should choose". |

## Operational (all suites)

- `calls`, `http_errors`, `error_rate`, `finish_reasons`.
- `latency_p50_s` / `p95` / `max`: HTTP round trip, excluding rate-limit backoff.
- `rate_limit_retries`: HTTP 429s retried by the harness. These aren't counted as errors, because production does *not* retry and would show "AI failed".
- `prompt_tokens`, `output_tokens`, `thoughts_tokens`: from Gemini `usageMetadata`. Gemini 2.5 "thinking" tokens are billed as output.
- `cost_usd`, `avg_cost_usd_per_call`: tokens × `model.PRICING_USD_PER_M`. These are list prices to verify before quoting; offline cost is 0.

## Result file

`evals/results/ai_<live|offline>_<UTCstamp>.json`, plus `ai_latest.json` for live runs and
`ai_offline_latest.json` for offline runs, and a `.md` summary beside each.

```
schema_version, mode, model, generated_at, duration_s, args, dataset, prompt_versions,
pricing_usd_per_million_tokens,
headline: {flat key metrics for reports}
operational: {all: {...}, extraction: {...}, recommendation: {...}, performance: {...}}
suites:
  extraction:                 {summary, stability, cases: [{id, title, format, tags, runs: [
                                 {ok, error, wall_s, call, schema_errors, raw, final, grounding, output}]}]}
  recommendation_explanation: {summary, stability, cases: [{id, title, runs: [
                                 {ok, source, note, wall_s, call, score, output}]}]}
  performance_explanation:    (same shape)
```

## Running

```
cd backend
.venv/bin/python -m evals.ai.run                               # offline (fake model)
.venv/bin/python -m evals.ai.run --live                        # each case once
.venv/bin/python -m evals.ai.run --live --repeat 3 --repeat-only Q01,Q05,R01,P06
.venv/bin/python -m pytest evals/ai -q -p no:cacheprovider     # harness self-check
```

Offline mode answers with ground truth plus planted mistakes (see `fake.py`). The self-check
asserts that every planted mistake is caught and nothing else is.
