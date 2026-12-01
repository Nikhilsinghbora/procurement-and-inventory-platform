# Decisions & pending stakeholder validations

Source spec: `docs/Apex_AI_Procurement_FRD_TRD_v0.2.pdf` (section 8 lists open items).
Everything below marked **PENDING** is an implementation default, not approved Apex policy.

## Implemented Phase 1 defaults

| # | Topic | Default implemented | Status |
|---|-------|--------------------|--------|
| D1 | Role → permission mapping | Seeded from `backend/app/core/rbac.py`; editable by System Admin in UI (audited). Inventory adjustment granted to Procurement Manager, Senior Management, Admin. | **PENDING** – confirm who may adjust stock |
| D2 | Opening-stock verification | Single step: a user with `inventory.opening.count` (Warehouse Operator) enters the physical count, which posts immediately. Verifier + timestamp recorded. | **PENDING** – Apex may want count + second-person approval |
| D3 | Blind counting | UI hides the spreadsheet reference qty until counted; variance vs reference recorded in audit. | Proposed |
| D4 | Opening-balance correction | OPENING_BALANCE transactions are not reversible; corrections via ADJUSTMENT with reason. | Proposed |
| D5 | Stock buckets | USABLE, QUARANTINE, REJECTED, DAMAGED per material × warehouse × batch. Only USABLE is ever available. | Per FRD FR-04/FR-12 |
| D6 | Quantity precision | 4 decimal places (`NUMERIC(18,4)`), rejected rather than rounded. | Proposed |
| D7 | Material code | Upper-cased, unique, immutable after creation. | Proposed |
| D8 | Material master import | Atomic (all-or-nothing); existing codes skipped, never overwritten. | Proposed |
| D9 | System barcode format | `APX` + 9-digit sequence, CODE128. Material-level only (no batch labels yet). | **PENDING** – FRD §8 "Barcode approach" |
| D10 | Free material issue | Not exposed. Issue only via requisition (Phase 2), per FR-03. | Per FRD |
| D11 | Auth | Email + password, JWT (8h), tokens revoked on deactivate/password change. Token held in browser sessionStorage. | Revisit: SSO? httpOnly cookie? |
| D12 | AI provider | Google Gemini (key via `GEMINI_API_KEY`), used from Phase 3. | Decided by project team |

## Implemented Phase 2 defaults

| # | Topic | Default implemented | Status |
|---|-------|--------------------|--------|
| D13 | Requisition shape | One material per requisition (the FRD lists material/spec/qty in the singular). | Proposed |
| D14 | Requisition approval | Setting `requisition.approval_required` = **off**. When on, holders of `requisitions.approve` (Procurement Manager, Senior Management) approve. Self-approval is blocked. | **PENDING**: FRD §8 "Material issue approval" |
| D15 | Demand collection window | 180 minutes (setting `demand.collection_window_minutes`, allowed 15–1440). Project team chose the 3–4 h default. | **PENDING**: Apex to confirm the duration |
| D16 | Consolidation scope | Per material, across both plants. The RFQ shows the delivery split per plant. | **PENDING** |
| D17 | Allocation order | Priority → required-by → first come. When stock is lost, reservations are released lowest priority / latest need first. | Proposed |
| D18 | Changing requisitions | After approval the quantity can only be reduced; more material needs a new requisition. | Proposed |
| D19 | Issue verification | Issue only from the requisition's own reservation. A scan is optional but recorded, and must match the material. | Proposed |
| D20 | Demand after the window | Never added silently: procurement is notified and reopens the requirement (new window, new version). A requirement whose shortage is fully covered by stock auto-cancels at finalisation. | Proposed (FR-05) |
| D21 | Contact verification | Four-eyes: whoever entered or changed a contact can't verify it. Changing an email or number resets verification. | **PENDING** |
| D22 | RFQs to unverified contacts | Allowed, with an "unverified" warning in the UI. | **PENDING**: could be made blocking |
| D23 | Channels | Email via SMTP (Mailpit in dev). WhatsApp, phone and portal are manual until providers are chosen. Inbound replies arrive through a provider-agnostic webhook with a shared secret. | **PENDING**: FRD §8 provider selection |
| D24 | RFQ follow-up | Due at the quote deadline; then every 24 h, up to 2 automatic email reminders, then escalation to the RFQ owner and managers (settings `rfq.*`). | **PENDING** |
| D25 | Manually recorded replies | Trusted if recorded against a verified contact, or by a verifier who states how identity was confirmed. Otherwise a second person verifies in the Supplier inbox. | Proposed |
| D26 | New permissions | `requisitions.*`, `procurement.*`, `suppliers.*`, `rfq.manage`, `settings.manage`. Seeded defaults are in `rbac.py`. New permissions are added to existing roles on upgrade without overwriting admin edits. | **PENDING** (with D1) |

## Implemented Phase 3 defaults

| # | Topic | Default implemented | Status |
|---|-------|--------------------|--------|
| D27 | Purchase approval bands | Every purchase needs one human approval by someone other than the submitter. Value incl. tax and freight ≤ ₹5,00,000 (setting `purchase.approval_l1_max_value`): level 1 (Procurement Manager or Senior Management). Above: level 2 (Senior Management). PO amendments use the band of the new total. | **PENDING**: FRD §8 approval thresholds, delegation and emergency exceptions |
| D28 | Quotation validation | AI-read and manually entered quotations both need a person (`quotations.manage`) to validate them. Blocking issues (no price/quantity, no line for the material) must be fixed; warnings must be acknowledged. A second person isn't required. | **PENDING**: Apex may want four-eyes on validation |
| D29 | Recommendation scenarios and weights | CRITICAL (material flagged critical): quality 40, price 20, delivery 20, fulfilment 15, payment 5. URGENT (urgent requisition or needed within 3 days): delivery 45, price 20, fulfilment 20, quality 10, payment 5. PARTIAL (no supplier can supply everything): fulfilment 35, price 30, delivery 20, quality 10, payment 5. NORMAL: price 45, delivery 20, quality 15, fulfilment 10, payment 10. If more than one applies, the first in this order wins. Outside URGENT, delivery only loses points when it would miss the required-by date. A criterion the supplier didn't state scores 0 and is listed as missing. | **PENDING**: weights and precedence |
| D30 | Supplier reliability in recommendations | Superseded in Phase 5 by D53: verified history is now scored. Suppliers with no PO history are still flagged as new and are not penalised. | Superseded |
| D31 | Overriding the recommendation | Allowed without a reason (FR-09); approvers see that it was overridden. Setting `purchase.override_justification_required` makes a reason mandatory. | Proposed (FR-09) |
| D32 | Partial allocation | Allocating less than the requirement needs a recorded reason (an authorised exception). Allocating more is blocked; adjust the requirement quantity first. | Proposed (FR-10) |
| D33 | Locked PO terms | PO terms live in revisions the database won't let anyone edit, each with a SHA-256 hash. A change needs an amendment with a reason and the supplier's agreement reference, approved by a different authorised person. Quotes that arrive after the PO is confirmed are recorded and flagged but never applied. | Proposed (FR-11) |
| D34 | AI grounding | Gemini must quote the source text for each value. If that text isn't in the readable document, the value is removed. Values from scans or images are flagged for a person to check. Recommendation explanations that state a number not in the computed data are thrown away and replaced by a generated summary. | Proposed (TRD 6.4) |
| D35 | PO cancellation | Requires `po.amend` and a reason. If no other PO is active, the requirement goes back to FINALISED for a new allocation. If a newer requirement is already open for the material, it stays ORDERED and procurement is told. | Proposed |
| D36 | New permissions | `quotations.manage`, `purchase.propose` (procurement), `purchase.approve_l1` (Procurement Manager, Senior Management), `purchase.approve_l2` (Senior Management), `po.read` (procurement, finance, warehouse, quality, management), `po.manage` (procurement), `po.amend` (Procurement Manager, Senior Management). | **PENDING** (with D1) |

## Implemented Phase 4 defaults

| # | Topic | Default implemented | Status |
|---|-------|--------------------|--------|
| D37 | Inspection of every receipt | All deliveries go to QUARANTINE and need a quality inspection before any quantity is usable. There is no skip-inspection list for low-risk materials yet. | **PENDING**: Apex may want direct-to-stock for some categories |
| D38 | Receiver ≠ inspector | The person who received the goods can't inspect them (setting `quality.inspector_must_differ`). Inspection results are final; corrections need a controlled inventory adjustment. | Proposed |
| D39 | Over-receipt | Refused by default (setting `receipt.over_receipt_tolerance_percent` = 0). | **PENDING** |
| D40 | Replacement deadline and reminders | Default deadline is 5 days after rejection (setting). The handler gets a reminder, and the supplier an email, 1 day before; overdue cases escalate once to procurement managers. Deadlines can be extended (later date and a reason required) by `replacement.manage` holders. | **PENDING**: FRD §8 replacement schedule, escalation and extension authority |
| D41 | Unreplaced quantity | Closing a case writes off whatever is outstanding. A credit note becomes due, and a linked SHORTFALL requirement is created (FINALISED, parent = original requirement) unless the handler declines. Shortfall requirements are outside the one-active-requirement-per-material rule and can't be reopened. | Proposed (FR-13) |
| D42 | Closing a PO short | When the supplier won't deliver the rest, a `replacement.manage` holder closes the PO short with a reason; the undelivered quantity is re-procured the same way. Cancelling is only possible before anything is received. | Proposed (FR-10 "authorised exception") |
| D43 | Requirement completion | A requirement becomes FULFILLED when all its POs are CLOSED: each line accepted in full or covered by a written-off or short-closed exception. | Proposed (FR-10) |
| D44 | Invoice matching | Payable qty = invoiced qty, capped by accepted qty not already claimed by earlier invoices; accepted includes replacements, capped at the order. Price and GST are paid at the lower of PO and invoice, with 0% price tolerance (setting). Freight is paid up to the PO freight. The printed total must match the lines within ₹1. | **PENDING**: FRD §8 tax, freight, discounts and tolerances |
| D45 | Invoice approval | Finance approves only the undisputed amount; the rest is held and can be approved later once resolved. The person who recorded the invoice can't approve it (setting `invoice.four_eyes_required`). Approvers: Finance, Senior Management. | **PENDING** |
| D46 | Credit notes | Only for rejected quantity the supplier won't replace (refund chosen, or written off), so a replacement and a credit note can't both cover the same goods. Verified when the supplier's credit note is within ₹1 of the amount requested; otherwise flagged. | Proposed (FR-14) |
| D47 | Receiving store | The receiver picks the store. A requirement consolidated across plants is received into one store, and requisitions at the other plant need a stock transfer. | **PENDING**: splitting a delivery by plant at receipt |
| D48 | New permissions | `receipts.create` (Warehouse), `quality.inspect` (Quality), `replacement.manage` (Procurement), `invoices.read` (Finance, Procurement Manager, Senior Management), `invoices.manage` (Finance), `invoices.approve` (Finance, Senior Management). | **PENDING** (with D1) |

## Implemented Phase 5 defaults

| # | Topic | Default implemented | Status |
|---|-------|--------------------|--------|
| D49 | Supplier metric definitions | Delivery: share of the ordered quantity received by the promised date, per sent PO that is due or fully delivered; short-closed quantity is not counted. Quality: accepted ÷ received per inspected line, replacements included. Price: lowest landed price ÷ own landed price, per requirement with competing validated quotes. Responsiveness: on time 1, late 0.5, none 0, per RFQ answered or past its deadline. | **PENDING**: FRD §8 metric definitions, treatment of exceptional events (force majeure, buyer-caused delay) |
| D50 | Rating weights and grades | Delivery 35, quality 35, price 15, responsiveness 15 (settings). Weights are renormalised over the metrics that are scored. A ≥ 85, B ≥ 70, C ≥ 55, else D. | **PENDING**: FRD §8 weighting |
| D51 | Minimum sample and window | At least 3 POs due (delivery), 3 inspected lines (quality), 2 competitive quotes (price) and 2 RFQs (responsiveness), over 365 days (settings). Without a scored delivery or quality metric the supplier is NOT_RATED; that never disqualifies or penalises them. | **PENDING**: FRD §8 minimum sample size |
| D52 | Recalculation | After each receipt, receipt cancellation, inspection and quotation validation (background task), plus daily and on demand. A snapshot is stored only when the facts change. Formula version `v1` is stamped on each snapshot. | Proposed |
| D53 | History in recommendations | New "history" criterion = effective rating score (an override counts as its grade-band midpoint: A 92.5, B 77.5, C 62.5, D 40). Weights: NORMAL 10, URGENT 10, CRITICAL 20, PARTIAL 10; the other criteria were reduced to make room (see `recommendations.WEIGHTS`). Unrated suppliers: criterion left out, weights renormalised. | **PENDING** (with D29) |
| D54 | Advanced allocation options | Besides the greedy strategies: the lowest total cost found by checking every combination of up to 3 suppliers (incl. tax and freight). For critical materials, or when the best-scored supplier is rated C or D, a diversified split gives the main supplier 70% (setting `allocation.diversify_primary_share_percent`). The ranking stays by score; humans choose. | Proposed (FR-10, TRD 7.3) |
| D55 | Rating override authority | `suppliers.rating_override`, held by Procurement Manager only (Senior Management can see but not override). Reason of at least 10 characters is mandatory; an end date is optional. Overrides never change the calculated rating or any transaction. Clearing is a separate entry with a reason. | **PENDING**: FRD §8 override authority |
| D56 | "Low stock" on the inventory dashboard | The material master has no reorder levels, so "low stock" means materials with open shortage tickets (demand that stock can't cover). | **PENDING**: add reorder/safety levels if Apex keeps them |
| D57 | Report access | Each dashboard needs the matching existing read permission: inventory → `inventory.read`, procurement → `procurement.read`, supplier → `suppliers.read`, finance → `invoices.read`. | Proposed |

## Deployment and performance

| # | Topic | Decision | Status |
|---|---|---|---|
| D58 | Database access under load | Load testing (50 concurrent users) showed list pages issuing up to 2,048 SQL statements and the 15-connection pool timing out. Fixed: child collections (material barcodes, supplier contacts/materials, requirement lines) load only when used; list pages batch their related rows (`invoices.prefetch_po_facts`, requirement/receipt list helpers); shortage and "to issue" lists filter and page in SQL. Responses unchanged (136 recorded responses compared byte-for-byte). Pool per process: 10 + 10 overflow, 10 s wait, then HTTP 503 "server busy" with Retry-After instead of a 500. | Done |
| D59 | Hosting | Supabase (Postgres via transaction pooler + Storage via S3 API), Render (API, Celery worker, beat, Key Value), Vercel (Next.js, proxies `/api`). Supabase Data API roles have no access to application tables (migration 0006). | Proposed |
| D60 | Account passwords | No public sign-up. A password an administrator sets (new user, admin reset) is temporary: until the user picks their own, the API answers only `/auth/me` and `/auth/change-password` (403 `password_change_required`), and the web app shows the change-password screen. Self-service "Forgot password?": a link emailed to the account, valid 30 min (`PASSWORD_RESET_MINUTES`), single use (bound to the current password hash), signed with a key separate from login tokens; using it signs out every session. The request endpoint answers the same for unknown emails and sends at most one email per account per 2 min. Links point at `FRONTEND_URL`. Needs a real mail provider (`EMAIL_BACKEND=smtp`) before outsiders rely on it; with the log backend the link is only written to the API log (outside production). | Done |

## Open items from FRD §8 (not needed until later phases)

| Item | Needed by | Notes |
|------|-----------|-------|
| Approval delegation and emergency exceptions | Phase 3+ | Bands are configurable (D27); delegation is not built yet |
| Supplier rating formula, weights, min sample size | Phase 5 | Defaults in D49–D51 |
| Rating override authority | Phase 5 | Default in D55 |
| Invoice/tax: freight, discounts, partial invoices, tolerance | Phase 4 | Defaults in D44; discounts / TDS / GST input credit not modelled |
| Replacement reminder schedule, escalation, extension authority | Phase 4 | Defaults in D40 |
| Email / WhatsApp provider; supplier portals with APIs | Phase 2–3 | Adapters plug into `services/messaging.py` and `/integrations/inbound` (D23) |
| Barcode standard, label printing, scanners, batch/lot rules | Phase 1 (soft) | Scanner works as keyboard wedge today |
| Users, peaks, availability, backup/RPO/RTO | Before go-live | |
