# Apex AI Procurement & Supply Chain Coordinator

Greenfield procurement + inventory platform for Apex Industrial Components
(spec: [`docs/Apex_AI_Procurement_FRD_TRD_v0.2.pdf`](docs/Apex_AI_Procurement_FRD_TRD_v0.2.pdf)).

**Core principle:** deterministic code for stock, quantities, money, approvals and permissions;
AI only for extraction, interpretation and explanation; humans approve every commitment.

## Status

| Phase | Scope | State |
|---|---|---|
| 1 Foundation | Auth, RBAC, facilities/warehouses, material master + barcodes, verified opening stock, append-only inventory ledger, audit log | **Done** |
| 2 Demand & procurement | Requisitions, reservations, shortages, demand consolidation, suppliers, RFQs | **Done** |
| 3 Quotations & purchasing | Gemini extraction, comparison, recommendations, approvals, POs | **Done** |
| 4 Receipt & finance | GRN, QC, rejection/replacement, 3-way match, credit notes | **Done** |
| 5 Optimisation | Supplier performance, rating overrides, history-aware allocation, reporting | **Done** |

Open policy questions and the defaults used: [`docs/decisions.md`](docs/decisions.md).

## Stack

Next.js 15 (React 19, Tailwind 4) · FastAPI · PostgreSQL 16 · SQLAlchemy 2 + Alembic ·
Redis + Celery · MinIO (S3) · Google Gemini (REST, schema-constrained JSON)

```
backend/   FastAPI app (app/), Alembic migrations, seed script, pytest suite
frontend/  Next.js app; /api/* is proxied to the backend (single origin)
docs/      Spec + decisions log
infra/     Container init scripts
```

## Run with Docker

```bash
cp .env.example .env          # set JWT_SECRET and BOOTSTRAP_ADMIN_PASSWORD
docker compose up --build     # or: docker-compose up --build (v1.25+)
```

- Web: http://localhost:3000 · API docs: http://localhost:8000/api/docs · MinIO console: http://localhost:9001
- Mailpit (catches outbound RFQ emails in dev): http://localhost:8025
- With `SEED_DEMO=true`: 2 plants, 3 warehouses, 5 materials, 3 suppliers with verified contacts,
  and one user per role (`production@`, `warehouse@`, `buyer@`, `procmanager@`, `director@`,
  `finance@`, `quality@apex.local`, password `Demo!Pass123`).

> **AI:** put `GEMINI_API_KEY=...` in `.env` (never in code or chat). Without it everything still
> works: quotations are entered by hand and recommendation explanations are generated from the
> computed figures. `GET /api/v1/ai/status` shows whether AI is on. Model: `GEMINI_MODEL`
> (default `gemini-2.5-flash`).

> If you get `permission denied ... docker.sock`, run `sudo usermod -aG docker $USER` and log in again.

## Local development (without Docker)

```bash
# backend (Python 3.12, uv)
cd backend
uv sync
export DATABASE_URL=postgresql+psycopg://apex:apex@localhost:5432/apex
uv run alembic upgrade head
uv run python -m scripts.seed --demo
uv run uvicorn app.main:app --reload

# frontend
cd frontend && npm install && npm run dev      # API_ORIGIN defaults to http://localhost:8000
```

## Tests

Integration tests run against real PostgreSQL. Row locks, constraints and triggers are part of what's tested.

```bash
cd backend
TEST_DATABASE_URL=postgresql+psycopg://apex:apex@localhost:5432/apex_test uv run pytest
uv run ruff check .
cd ../frontend && npx tsc --noEmit
```

## Phase 2: demand → procurement flow

1. **Requisition** (production): material, store, qty, required-by, priority, and what to do if short
   (partial issue or wait for the full quantity). Approval applies only if the
   `requisition.approval_required` setting is on. Nobody can approve their own requisition.
2. **Reservation**: approved requisitions immediately reserve *available* stock, which is USABLE
   on hand minus open reservations. Quarantine, rejected and damaged stock is never available.
   Allocation order is priority, then required-by date, then first come.
3. **Shortage ticket**: whatever cannot be reserved. The requester is notified with the requested,
   available and short quantities. The ticket stays live: stock that arrives later is reserved
   automatically and the shortage shrinks.
4. **Issue**: the warehouse scans the barcode, which must match the material, then enters the
   counted quantity. An issue can only consume that requisition's own reservation, and prints an
   issue slip.
5. **Procurement requirement**: shortages for the same material are consolidated during the demand
   collection window (default 180 min, configurable). After the window the requirement is
   finalised. Demand that arrives later waits until procurement *reopens* the requirement. Every
   change is stored as an immutable version. The procurement quantity can be adjusted with a reason.
6. **Suppliers and RFQs**: the shortlist puts mapped suppliers first and keeps new suppliers
   eligible. RFQs go out by email automatically. WhatsApp, phone and portal RFQs are sent by the
   employee and confirmed in the app. Each supplier's send status, follow-up date, reminders and
   response are tracked separately.
7. **Supplier replies**: email and WhatsApp replies arrive through the provider webhook
   (`POST /api/v1/integrations/inbound`, header `X-Webhook-Secret`). Phone and portal replies are
   entered manually, with attachments. A reply is attributed automatically **only** if it comes
   from a verified contact. Everything else goes to the Supplier inbox for a second person to
   verify.

Background jobs (Celery beat) close collection windows every minute and run RFQ follow-ups every
15 minutes. Both also run lazily, so correctness doesn't depend on the scheduler being up.

## Phase 3: quotation → purchase order flow

1. **Read the quotation**: on the RFQ page, a reply from a verified supplier (email/WhatsApp body,
   PDF, Excel or image) can be *read as a quotation*. Gemini extracts the supplier reference,
   validity, payment terms, delivery, freight, quality compliance, and per line the quantity,
   price, tax, MOQ, spec compliance and deviations. It must quote the source text for each value.
   Phone and portal quotes can be entered by hand.
2. **Check and validate**: the system checks for missing fields, arithmetic mismatches, partial
   offers, MOQ above need, late delivery, expiry, UOM and spec deviations, and AI values not found
   in the document. A person compares each value with the original file, which is stored unchanged,
   fixes it if needed and validates. Only validated quotations are used. A supplier's revised quote
   becomes a new revision and supersedes the old one.
3. **Compare**: a comparison sheet with landed unit price (incl. tax and freight), delivery against
   the required-by date, payment terms, validity, compliance and per-criterion scores. It exports
   to Excel; the database stays the source of truth.
4. **Recommend**: the system detects the scenario (critical material, urgent, partial availability
   or normal), weights the criteria, and builds single-supplier and split allocations (up to 3
   suppliers) with total cost, weighted average unit price, latest delivery and unallocated
   quantity. Gemini explains the top option, the trade-offs, risks and missing information. That
   text is rejected if it contains numbers not in the computed facts.
5. **Submit and approve**: procurement submits an allocation (the recommendation or their own; an
   override is flagged). Approval is value-based: level 1 up to ₹5,00,000, level 2 above
   (configurable). Nobody can approve their own submission. Approval re-checks that the
   requirement quantity hasn't changed and the quotations are still current and valid.
6. **Purchase orders**: approval generates one PO per supplier. The requirement becomes ORDERED and
   its RFQs close. POs are emailed to the supplier, or sent manually and confirmed. They print as
   a PO document.
7. **Locked terms and amendments**: confirmed terms can't be edited. A mutually agreed change is an
   amendment with a reason and the supplier's agreement reference, approved by another authorised
   person. It becomes revision N+1 and earlier revisions stay. Quotes that arrive after
   confirmation are recorded and flagged, never applied.

## Phase 5: supplier performance, overrides, reporting

1. **Performance from verified records only** (FR-15). Four metrics per supplier, calculated over a
   rolling window (365 days by default):
   - **Delivery reliability**: for each sent PO that is due or fully delivered, the share of the
     ordered quantity received by the promised date. Quantity someone closed short is not held
     against the supplier.
   - **Quality acceptance**: accepted ÷ received for each inspected delivery line, replacements
     included.
   - **Price competitiveness**: the lowest landed price ÷ this supplier's landed price, on each
     requirement where another supplier also quoted.
   - **Responsiveness**: each RFQ scores 1 if answered by the deadline, 0.5 if answered late and
     0 if not answered.

   A metric is scored only once it has the minimum sample. The rating is the weighted average of
   the scored metrics: A ≥ 85, B ≥ 70, C ≥ 55, D below that. Without a scored delivery or quality
   metric the supplier is NOT_RATED, which never counts against them.
2. **Three separate layers.** None of them is ever edited.
   - Raw metrics and calculated scores are stored as snapshots (`supplier_performance`). A new
     snapshot is written only when the facts change.
   - Manager overrides are kept separately (`supplier_rating_overrides`).
   - AI or template explanations are kept separately too (`supplier_performance_explanations`).
     An AI explanation that states a number not in the data is discarded.
3. **When ratings update.** Ratings are recalculated after each receipt, receipt cancellation,
   inspection and quotation validation. All ratings are also recalculated daily, because time
   passing makes open POs late. There is a manual "Recalculate" button as well.
4. **Rating override** (`suppliers.rating_override`, Procurement Manager):
   - Pick a grade and give a mandatory reason (at least 10 characters); an end date is optional.
   - The calculated grade stays visible next to the override, and you're warned when it changes
     after the override was set.
   - Clearing an override is a new entry with its own reason. Every override is in the audit log.
5. **History-aware allocation** (FR-09/10):
   - Recommendations gain a **history** criterion: the supplier's effective rating score. An
     override counts as the midpoint of its grade band.
   - An unrated supplier's history is left out and its other criteria are reweighted, so new
     suppliers aren't penalised.
   - Weak ratings, low delivery reliability or quality acceptance, and overrides appear as risks.
   - Two new allocation options:
     - The **lowest total cost** split, found by checking every combination of up to 3
       suppliers. Freight makes the simple strategies miss it.
     - A **diversified** split (70/30 by default) for critical materials, or when the best-scored
       supplier is rated C or D.
6. **Reports** (`/reports`, Excel export) cover the four dashboards of TRD 6.8:
   - **Inventory:** usable, reserved, available, quarantine, rejected; short materials; pending
     receipts; deliveries in quarantine.
   - **Procurement:** open requirements, active RFQs, quotations to review, approvals, confirmed
     POs and value, delayed deliveries.
   - **Supplier:** scorecard and override history.
   - **Finance:** invoices pending, discrepancies, credit notes pending, verified invoices,
     unpaid approved invoices, payments.

   Each report needs the matching read permission.

## Phase 4: receipt → quality → invoice flow

1. **Goods receipt** (warehouse): count what arrived against the PO, with batch, challan number and
   store. It goes to QUARANTINE: on hand, but never available. Partial and multiple deliveries are
   fine; deliveries beyond the order are refused. A receipt entered in error can be cancelled
   before inspection, which reverses the stock.
2. **Quality inspection** (a different person): accepted + rejected must equal received. A
   rejection needs a reason, and photos or test reports can be attached. Accepted stock moves to
   USABLE and is immediately reserved for waiting requisitions. Rejected stock moves to REJECTED.
   Results are final.
3. **Replacement / refund case** for every rejection: record the supplier's commitment (replace X
   by a date, or refund), extend the deadline with a reason, receive and inspect the replacement,
   return rejected goods (gate pass). Reminders go out before the deadline and overdue cases
   escalate. Anything not replaced is written off: a credit note becomes due and a linked
   re-procurement requirement is created (the FRD example: 20 due, 15 arrive, 5 re-procured).
4. **PO completion**: a PO closes when every line is accepted, or the gap is covered by a written-off
   case or a short-close with a reason. The requirement is FULFILLED when all its POs are closed.
5. **Invoice** (finance): record what the supplier billed. The reconciliation statement compares
   ordered, received, accepted (incl. replacements), rejected and invoiced quantity, price and GST.
   It shows the accepted value, the discrepancy and the reason for each dispute.
6. **Approve, credit notes, payment**: approve the undisputed amount and hold the rest. Request a
   credit note for rejected quantity that won't be replaced, which is emailed to the supplier,
   then record and verify the supplier's credit note. Record payments. Payment status is
   separate from delivery status.

## Phase 4 integrity guarantees

| Rule (spec) | Enforcement |
|---|---|
| Only accepted quantity enters usable stock (FR-12, §11) | Receipts post to QUARANTINE; only the inspection moves stock, through the ledger, to USABLE/REJECTED; receipt movements can't be reversed generically |
| Rejected goods tracked separately (FR-12) | REJECTED bucket, never available; returns to the supplier are ledger movements |
| Replacement-pending quantity separate from stock (FR-13) | It lives on the case, not in inventory, until received and accepted |
| Supplier shortfall re-procured, not lost (FR-13) | Written-off quantity creates a linked SHORTFALL requirement |
| Three-way match and statement (FR-14) | Per line: PO revision vs receipts/inspection vs invoice. FRD example tested: 300 × ₹720 with 280 accepted gives ₹2,01,600 payable and ₹14,400 disputed |
| No duplicate payment for replacements (FR-14) | Accepted quantity is allocated across invoices in order and capped at the order; a second invoice for replacement goods pays nothing |
| Approve undisputed portion only (FR-14) | Approvals are incremental, append-only, each storing the reconciliation it was based on; four-eyes |
| Credit note linked to invoice and PO (FR-14) | Credit note references invoice, PO line and case; only for rejected quantity that won't be replaced |
| Procurement completion separate from payment (FR-14) | PO/requirement status and invoice payment status are independent fields |

## Phase 3 integrity guarantees

| Rule (spec) | Enforcement |
|---|---|
| AI must not invent quotation values (FR-09, TRD 6.4) | Each AI value needs a source quote that is checked against the document text; unmatched values are removed. Scans are flagged for a manual check. Human validation is mandatory |
| Database is the source of truth; Excel is export only (FR-08) | Comparison is computed from validated rows; `.xlsx` is generated on demand |
| AI recommendations show their data and trade-offs (§11) | Stored immutably with candidates, per-criterion scores, options, risks and missing information. Explanation numbers are checked against the facts |
| AI never commits a purchase (FR-09) | POs are created only inside the approval transaction, by a human with the required level |
| Value-based approval; no unauthorised confirmation (FR-11) | Approval level from the value band, checked in the service layer; self-approval blocked; approvals table is append-only |
| Confirmed terms can't change silently (FR-11, §11) | PO revisions and items are append-only (DB trigger) with a SHA-256 terms hash. Changes go only through an approved amendment |
| No stale approvals | Approval fails if the requirement quantity or status changed, or a quotation was superseded or expired. One pending proposal per requirement (partial unique index) |
| Separate POs per supplier (FR-10) | Generated per supplier from the approved allocation. Partial allocation requires a recorded exception |

## Phase 2 integrity guarantees

| Rule (spec) | Enforcement |
|---|---|
| Reserve to prevent duplicate allocation (FR-04) | Per-material advisory lock taken before any stock or reservation change; tested with 20 concurrent requisitions |
| Rejected / quarantine stock never available (FR-04) | Availability counts only USABLE buckets, minus open reservations |
| Every issue traceable to an authorised requisition (FR-03) | `MATERIAL_ISSUE` is posted only by `requisitions.issue`, referencing the MR number; quantity ≤ that MR's reservation |
| Transfers can't take reserved stock | Transfer checks unreserved stock. Damage and adjustments (physical facts) re-balance reservations instead |
| No duplicate procurement (FR-05) | Partial unique index: one unconfirmed requirement per material; only one open RFQ per requirement (revisions supersede) |
| No silent change after the window (FR-05) | Late demand waits for an explicit reopen; versions table is append-only (DB trigger) |
| Company name ≠ identity (FR-07) | Automatic attribution only from VERIFIED contacts. Contact verification and message verification are four-eyes. Changing an email or number resets verification |
| Retried webhooks/requests are safe (TRD 6.6) | Provider message id is unique; `Idempotency-Key` header on issues |
| Original supplier documents preserved | Attachments stored unchanged in object storage, addressed by SHA-256 |

## Phase 1 integrity guarantees (and where they're enforced)

| Rule (spec) | Enforcement |
|---|---|
| Imported spreadsheet qty never becomes stock (FR-01) | Import creates `PENDING_VERIFICATION` entries only; ledger posts `counted_quantity` only; DB CHECK requires verifier + timestamp for `POSTED` |
| Ledger is never silently edited (FR-02) | Postgres triggers block UPDATE/DELETE/TRUNCATE on `inventory_transactions`, `inventory_transaction_lines`, `audit_logs` |
| Balances explainable from ledger (§11) | Balances only change in `services/ledger.py`, same DB txn as the ledger line; `/inventory/reconcile` proves it |
| No double allocation / overselling | `SELECT … FOR UPDATE` on stock buckets in canonical order; `CHECK (quantity >= 0)` |
| Barcode ≠ quantity (FR-02) | Lookup returns material only; every movement requires an entered quantity |
| Corrections are traceable | Reversal/adjustment entries with mandatory reason; audit log with before/after, actor, request id |
| Permissions at API layer (FR-16) | `require(P.…)` dependency on every route; UI hiding is cosmetic |
| Retried requests are safe (TRD 6.6) | `Idempotency-Key` header on stock movements |
