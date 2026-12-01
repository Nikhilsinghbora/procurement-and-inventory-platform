const TOKEN_KEY = "apex.token";

export class ApiError extends Error {
  constructor(public status: number, public code: string, message: string, public details?: unknown) {
    super(message);
  }
}

export function getToken(): string | null {
  try {
    return sessionStorage.getItem(TOKEN_KEY);
  } catch {
    return null;
  }
}

export function setToken(token: string | null) {
  try {
    if (token) sessionStorage.setItem(TOKEN_KEY, token);
    else sessionStorage.removeItem(TOKEN_KEY);
  } catch {
    /* storage unavailable */
  }
}

type Opts = { method?: string; body?: unknown; form?: FormData; params?: Record<string, unknown>; headers?: Record<string, string> };

export async function api<T = unknown>(path: string, opts: Opts = {}): Promise<T> {
  const url = new URL(`/api/v1${path}`, window.location.origin);
  for (const [k, v] of Object.entries(opts.params ?? {})) {
    if (Array.isArray(v)) v.forEach((x) => url.searchParams.append(k, String(x)));
    else if (v !== undefined && v !== null && v !== "") url.searchParams.set(k, String(v));
  }
  const headers: Record<string, string> = { ...(opts.headers ?? {}) };
  const token = getToken();
  if (token) headers.Authorization = `Bearer ${token}`;
  let body: BodyInit | undefined;
  if (opts.form) body = opts.form;
  else if (opts.body !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(opts.body);
  }
  const res = await fetch(url, { method: opts.method ?? (body ? "POST" : "GET"), headers, body });
  if (res.status === 401 && !path.startsWith("/auth/login")) {
    setToken(null);
    if (!window.location.pathname.startsWith("/login")) window.location.href = "/login";
  }
  if (res.status === 403 && !window.location.pathname.startsWith("/change-password")) {
    const peek = await res.clone().json().catch(() => ({}));
    if (peek?.detail?.code === "password_change_required") window.location.href = "/change-password";
  }
  if (res.status === 204) return undefined as T;
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    if (data?.error) throw new ApiError(res.status, data.error.code, data.error.message, data.error.details);
    const detail = data?.detail;
    if (Array.isArray(detail)) {
      const msg = detail.map((d: { loc?: string[]; msg: string }) => `${(d.loc ?? []).slice(1).join(".")}: ${d.msg}`).join("; ");
      throw new ApiError(res.status, "validation_error", msg);
    }
    if (detail?.code === "permission_denied") throw new ApiError(res.status, detail.code, `Missing permission: ${detail.missing.join(", ")}`);
    throw new ApiError(res.status, "error", typeof detail === "string" ? detail : `Request failed (${res.status})`);
  }
  return data as T;
}

export function newIdempotencyKey(): string {
  return crypto.randomUUID();
}

// ---- shared types ----
export type Page<T> = { items: T[]; total: number; limit: number; offset: number };
export type Role = { code: string; name: string };
export type Me = { id: number; email: string; full_name: string; roles: Role[]; permissions: string[]; must_change_password: boolean };
export type Barcode = { id: number; barcode: string; symbology: string; source: string; is_primary: boolean; is_active: boolean };
export type Material = {
  id: number; code: string; name: string; description: string | null; category: string; uom: string;
  specifications: Record<string, string>; is_active: boolean; is_critical: boolean; version: number; barcodes: Barcode[];
  created_at: string; updated_at: string;
};
export type MaterialBrief = { id: number; code: string; name: string; uom: string };
export type Facility = { id: number; code: string; name: string; address: string | null; is_active: boolean };
export type Warehouse = { id: number; code: string; name: string; facility_id: number; is_active: boolean; facility: Facility };
export type WarehouseBrief = { id: number; code: string; name: string };
export type SummaryRow = { material: MaterialBrief; warehouse: WarehouseBrief; usable: string; quarantine: string; rejected: string; damaged: string };
export type LedgerRow = {
  line_id: number; txn_id: number; txn_number: string; txn_type: string; performed_at: string; performed_by: string;
  material: MaterialBrief; warehouse: WarehouseBrief; stock_status: string; batch_no: string; quantity: string;
  balance_after: string; reference_type: string | null; reference_id: string | null; reason: string | null;
};
export type OpeningEntry = {
  id: number; material: MaterialBrief; warehouse: WarehouseBrief; batch_no: string; location: string | null;
  reference_quantity: string | null; reference_source: string | null; counted_quantity: string | null;
  status: string; remarks: string | null; verified_at: string | null; created_at: string;
};
export type AuditEntry = {
  id: number; occurred_at: string; actor_name: string | null; action: string; entity_type: string; entity_id: string;
  before: Record<string, unknown> | null; after: Record<string, unknown> | null; reason: string | null;
};
export type ImportReport = { dry_run: boolean; total_rows: number; created: number; skipped: Record<string, unknown>[]; errors: { row: number; error: string }[]; committed: boolean };
export type User = { id: number; email: string; full_name: string; employee_code: string | null; is_active: boolean; must_change_password: boolean; last_login_at: string | null; roles: Role[] };

// ---- Phase 2 ----
export type UserBrief = { id: number; full_name: string };
export type FacilityBrief = { id: number; code: string; name: string };
export type ShortageBrief = {
  id: number; number: string; status: string; quantity_short: string; initial_shortage: string;
  available_at_creation: string; requirement_id: number | null; requirement_number: string | null;
};
export type Requisition = {
  id: number; number: string; status: string; material: MaterialBrief; facility: FacilityBrief; warehouse: WarehouseBrief;
  specification: string | null; quantity_requested: string; quantity_reserved: string; quantity_issued: string;
  quantity_remaining: string; quantity_short: string; required_by: string; priority: string; fulfilment_preference: string;
  remarks: string | null; requested_by: UserBrief; created_at: string; approved_at: string | null; approval_note: string | null;
  close_reason: string | null; can_issue_now: boolean; shortage: ShortageBrief | null;
};
export type TxnLine = { id: number; material: MaterialBrief; warehouse: WarehouseBrief; stock_status: string; batch_no: string; quantity: string; balance_after: string };
export type Txn = { id: number; txn_number: string; txn_type: string; reference_type: string | null; reference_id: string | null; reason: string | null; performed_at: string; reversal_of_id: number | null; lines: TxnLine[] };
export type AvailabilityRow = { warehouse: WarehouseBrief; on_hand: string; reserved: string; available: string };
export type Shortage = {
  id: number; number: string; status: string; material: MaterialBrief; requisition_id: number; requisition_number: string;
  facility_code: string; quantity_requested: string; available_at_creation: string; initial_shortage: string; quantity_short: string;
  requirement_id: number | null; requirement_number: string | null; created_at: string;
};
export type RequirementLine = {
  id: number; requisition_id: number; requisition_number: string; facility_code: string; requested_by: string; required_by: string;
  priority: string; shortage_number: string; shortage_status: string; quantity_short: string; added_in_version: number; added_at: string; active: boolean;
};
export type Requirement = {
  id: number; number: string; status: string; material: MaterialBrief; window_opened_at: string; window_closes_at: string;
  finalised_at: string | null; shortage_quantity: string; adjusted_quantity: string | null; adjustment_reason: string | null;
  procurement_quantity: string; version: number; parent_requirement_id: number | null; cancel_reason: string | null; created_at: string;
  line_count: number; waiting_demand: string; latest_rfq_id: number | null; latest_rfq_number: string | null;
  latest_rfq_quantity: string | null; rfq_revision_needed: boolean;
};
export type RequirementDetail = Requirement & { lines: RequirementLine[]; waiting_shortages: ShortageBrief[] };
export type RequirementVersion = { id: number; version: number; event: string; snapshot: Record<string, unknown>; reason: string | null; created_at: string };
export type SupplierContact = {
  id: number; name: string; designation: string | null; email: string | null; phone: string | null; whatsapp: string | null;
  preferred_channel: string; is_primary: boolean; is_active: boolean; verification_status: string; verification_method: string | null; verified_at: string | null;
};
export type SupplierMaterial = { id: number; material: MaterialBrief; supplier_part_no: string | null; lead_time_days: number | null; min_order_qty: string | null; notes: string | null };
export type Supplier = {
  id: number; code: string; legal_name: string; trade_name: string | null; gstin: string | null; pan: string | null; address: string | null;
  city: string | null; state: string | null; country: string; payment_terms: string | null; currency: string; portal_url: string | null;
  notes: string | null; status: string; status_reason: string | null; version: number; created_at: string;
  contacts: SupplierContact[]; materials: SupplierMaterial[];
};
export type SupplierSuggestion = {
  supplier_id: number; code: string; name: string; mapped: boolean; lead_time_days: number | null; min_order_qty: string | null;
  rfqs_invited: number; rfqs_responded: number; is_new: boolean; default_contact_id: number | null; default_channel: string | null; contact_verified: boolean;
};
export type SupplierBrief = { id: number; code: string; legal_name: string };
export type RfqRecipient = {
  id: number; supplier: SupplierBrief; contact: { id: number; name: string; email: string | null; phone: string | null; whatsapp: string | null; verification_status: string } | null;
  channel: string; send_status: string; send_error: string | null; sent_at: string | null; follow_up_due_at: string | null;
  reminder_count: number; last_reminder_at: string | null; response_status: string; responded_at: string | null;
};
export type Rfq = {
  id: number; number: string; requirement_id: number; requirement_version: number; revision_of_id: number | null; material: MaterialBrief;
  quantity: string; specification: string | null; delivery_location: string | null; required_by: string | null; response_due_at: string;
  notes: string | null; status: string; created_at: string; sent_at: string | null; closed_at: string | null; recipients: RfqRecipient[];
};
export type Attachment = { id: number; filename: string; content_type: string; size_bytes: number; sha256: string; created_at: string };
export type Communication = {
  id: number; supplier: SupplierBrief | null; contact_id: number | null; rfq_id: number | null; direction: string; channel: string; kind: string;
  sender: string | null; recipient: string | null; subject: string | null; body: string | null; occurred_at: string; identity_status: string;
  identity_note: string | null; verified_at: string | null; recorded_by_id: number | null; extra: Record<string, unknown>; attachments: Attachment[];
};
export type Setting = { key: string; value: unknown; default: unknown; type: string; description: string; constraint: string; is_default: boolean; updated_at: string | null };
export type NotificationItem = { id: number; kind: string; title: string; body: string | null; link: string | null; created_at: string; read_at: string | null };

export async function downloadAttachment(a: Attachment) {
  const res = await fetch(`/api/v1/attachments/${a.id}`, { headers: { Authorization: `Bearer ${getToken()}` } });
  if (!res.ok) throw new ApiError(res.status, "download_failed", "Download failed");
  const url = URL.createObjectURL(await res.blob());
  const link = document.createElement("a");
  link.href = url;
  link.download = a.filename;
  link.click();
  URL.revokeObjectURL(url);
}

// ---- Phase 3: quotations, recommendations, approvals, purchase orders ----
export type Flag = { code: string; severity: "error" | "warning" | "info"; message: string; field: string | null };
export type QuotationItem = {
  id: number; line_no: number; material_id: number | null; description: string | null; specification_offered: string | null; uom: string | null;
  quantity_offered: string | null; unit_price: string | null; tax_percent: string | null; quoted_line_total: string | null; moq: string | null;
  delivery_days: number | null; complies_with_spec: boolean | null; deviation_note: string | null;
};
export type Quotation = {
  id: number; number: string; requirement_id: number; rfq_id: number | null; supplier: SupplierBrief; communication_id: number | null;
  revision_of_id: number | null; revision_no: number; status: string; supplier_reference: string | null; quote_date: string | null;
  valid_until: string | null; currency: string; payment_terms: string | null; payment_days: number | null; delivery_days: number | null;
  delivery_date: string | null; freight: string | null; quality_compliance: string | null; notes: string | null; declined: boolean;
  after_confirmation: boolean; extraction_method: string; extraction_model: string | null; extraction_error: string | null; flags: Flag[];
  created_at: string; validated_by_id: number | null; validated_at: string | null; validation_note: string | null; rejected_reason: string | null;
  row_version: number; items: QuotationItem[]; documents: { id: number; attachment: Attachment }[];
};
export type QuotationDetail = Quotation & {
  extraction: { raw?: Record<string, unknown> & { evidence?: { field: string; quote: string }[] }; grounding_flags?: Flag[] };
  requirement_number: string; material: MaterialBrief; requested_quantity: string; rfq_number: string | null;
};
export type Candidate = {
  candidate_id: number | null; quotation_id: number; quotation_number: string; revision_no?: number; supplier_id: number; supplier_code: string;
  supplier_name: string; description?: string | null; quantity_offered?: string; covers_full_quantity?: boolean; unit_price?: string;
  tax_percent?: string; freight?: string; landed_unit_price?: string; delivery_days?: number | null; expected_delivery?: string | null;
  meets_required_by?: boolean | null; payment_terms?: string | null; payment_days?: number | null; moq?: string | null; valid_until?: string | null;
  complies_with_spec?: boolean | null; deviation_note?: string | null; quality_compliance?: string | null; open_warnings?: string[];
  supplier_history?: { rfqs_invited: number; rfqs_answered: number; purchase_orders: number }; is_new_supplier?: boolean;
  eligible: boolean; ineligible_reason: string | null; scores?: Record<string, string | null>; performance?: { effective_grade: string; effective_score: string | null; calculated_grade: string; overridden: boolean; delivery_score: string | null; quality_score: string | null; avg_days_late: string | null; override_reason?: string }; total_score?: string; missing_for_scoring?: string[];
};
export type Comparison = {
  requirement_id: number; requirement_number: string; requirement_status: string; material: { id: number; code: string; name: string };
  uom: string; quantity_needed: string; required_by: string | null; scenario: string; scenario_reasons: string[]; weights: Record<string, number>; rows: Candidate[];
};
export type Allocation = {
  candidate_id: number; quotation_item_id: number; quotation_id: number; quotation_number: string; supplier_id: number; supplier_code: string;
  quantity: string; unit_price: string; tax_percent: string; value: string; freight: string; delivery_days: number | null;
};
export type AllocationOption = {
  kind: string; label: string; allocations: Allocation[]; allocated_quantity: string; unallocated_quantity: string; total_value: string;
  weighted_avg_unit_price: string | null; latest_delivery_days: number | null; supplier_count: number; score: string; diversified?: boolean;
};
export type Recommendation = {
  id: number; requirement_id: number; requirement_version: number; quantity_needed: string; scenario: string; scenario_reasons: string[];
  weights: Record<string, number>; candidates: Candidate[]; options: AllocationOption[]; recommended_option: number | null; risks: string[];
  missing_information: string[]; explanation: { summary?: string; tradeoffs?: string[]; risks?: string[]; missing_information?: string[]; ai_risk_notes?: string[] };
  explanation_source: string; ai_model: string | null; ai_note: string | null; created_by_id: number | null; created_at: string;
};
export type Approval = { id: number; approver_id: number; approver_name: string | null; approver_level: number; required_level: number; value: string; decision: string; note: string | null; decided_at: string };
export type Proposal = {
  id: number; number: string; requirement_id: number; requirement_number: string; material: MaterialBrief; requirement_quantity: string;
  allocated_quantity: string; shortfall_reason: string | null; recommendation_id: number | null; recommended_option: number | null;
  follows_recommendation: boolean | null; override_note: string | null; total_value: string; currency: string; required_level: number;
  status: string; submitted_by_id: number; submitted_by_name: string; submitted_at: string; note: string | null; decided_at: string | null;
  withdrawn_reason: string | null; can_approve: boolean;
  lines: { id: number; quotation_id: number; quotation_item_id: number; supplier: SupplierBrief; quantity: string; unit_price: string; tax_percent: string; value: string }[];
  approvals: Approval[]; purchase_orders: { id: number; number: string; supplier: string; status: string }[];
};
export type PoItem = { id: number; line_no: number; material: MaterialBrief; description: string | null; uom: string; quantity: string; unit_price: string; tax_percent: string; line_subtotal: string; line_tax: string };
export type PoRevision = {
  id: number; revision: number; quotation_id: number; currency: string; payment_terms: string | null; delivery_date: string | null;
  delivery_location: string | null; subtotal: string; tax_total: string; freight: string; total: string; terms_hash: string; reason: string | null;
  amendment_id: number | null; created_by_id: number; created_at: string; items: PoItem[];
};
export type Amendment = {
  id: number; po_id: number; base_revision: number; proposed: Record<string, unknown>; old_total: string; new_total: string; reason: string;
  supplier_agreement_ref: string; required_level: number; status: string; requested_by_id: number; requested_at: string; decided_at: string | null; approvals: Approval[];
};
export type Po = {
  id: number; number: string; proposal_id: number; requirement_id: number; supplier: SupplierBrief; status: string; current_revision: number;
  send_channel: string | null; send_status: string | null; send_error: string | null; sent_at: string | null; created_at: string;
  cancelled_at: string | null; cancel_reason: string | null; total: string | null; material: MaterialBrief | null; requirement_number: string | null;
};
export type PoDetail = Po & { revisions: PoRevision[]; amendments: Amendment[]; terms_intact: boolean; proposal_number: string | null };

export async function downloadFile(path: string, fallbackName: string) {
  const res = await fetch(`/api/v1${path}`, { headers: { Authorization: `Bearer ${getToken()}` } });
  if (!res.ok) throw new ApiError(res.status, "download_failed", "Download failed");
  const cd = res.headers.get("Content-Disposition") ?? "";
  const name = /filename="([^"]+)"/.exec(cd)?.[1] ?? fallbackName;
  const url = URL.createObjectURL(await res.blob());
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  link.click();
  URL.revokeObjectURL(url);
}

export function inr(v: string | number | null | undefined): string {
  if (v === null || v === undefined || v === "") return "—";
  return "₹" + Number(v).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

// ---- Phase 4: receipt, quality, replacement, invoices ----
export type ReceiptLine = { id: number; po_line_no: number; material: MaterialBrief; batch_no: string; quantity_received: string; quantity_accepted: string | null; quantity_rejected: string | null; rejection_reason: string | null };
export type Evidence = { id: number; filename: string; content_type: string; size_bytes: number; sha256: string; created_at: string };
export type Inspection = { id: number; number: string; result: string; notes: string | null; checks: Record<string, string>; inspector_id: number; inspector_name: string | null; inspected_at: string; evidence: Evidence[] };
export type Receipt = {
  id: number; number: string; kind: string; po_id: number; po_number: string | null; po_revision: number; replacement_case_id: number | null;
  supplier: SupplierBrief; warehouse: WarehouseBrief; delivery_date: string; supplier_delivery_ref: string | null; vehicle_ref: string | null;
  notes: string | null; status: string; received_by_id: number; received_by_name: string | null; received_at: string; cancel_reason: string | null;
  lines: ReceiptLine[]; inspection: Inspection | null;
};
export type CaseEvent = { id: number; event: string; data: Record<string, unknown>; note: string | null; actor_id: number | null; created_at: string };
export type ReplacementCase = {
  id: number; number: string; po_id: number; po_number: string | null; po_line_no: number; supplier: SupplierBrief; material: MaterialBrief;
  warehouse_id: number; batch_no: string; quantity_rejected: string; rejection_reason: string | null; resolution: string | null;
  quantity_promised: string | null; deadline: string | null; supplier_commitment: string | null; quantity_replaced: string; quantity_returned: string;
  quantity_written_off: string; quantity_outstanding: string; shortfall_requirement_id: number | null; status: string; escalated_at: string | null;
  created_at: string; closed_at: string | null; close_note: string | null; row_version: number; events: CaseEvent[];
};
export type PoLinePicture = {
  line_no: number; material_code: string; uom: string; ordered: string; received: string; accepted: string; rejected: string; pending_inspection: string;
  replacement_accepted: string; replacement_outstanding: string; written_off: string; accepted_total: string; outstanding_receipt: string;
  short_closed: string; open_cases: number; complete: boolean; unit_price: string; tax_percent: string;
};
export type PoReceiving = { po_status: string; short_closed: boolean; close_reason: string | null; lines: PoLinePicture[]; receipts: Receipt[]; cases: ReplacementCase[] };
export type Dispute = { reason: string; quantity: string; amount: string };
export type ReconLine = {
  po_line_no: number; material_code: string; uom: string; ordered: string; po_unit_price: string; po_tax_percent: string; received: string; accepted: string;
  replacement_accepted: string; rejected: string; pending_inspection: string; replacement_outstanding: string; written_off: string;
  invoiced_quantity: string; invoiced_unit_price: string; invoiced_tax_percent: string; invoiced_amount: string; payable_quantity: string;
  payable_unit_price: string; payable_tax_percent: string; payable_amount: string; accepted_value_pre_tax: string; discrepancy_pre_tax: string;
  disputes: Dispute[]; credit_note_eligible_quantity: string;
};
export type Reconciliation = {
  invoice_id: number; lines: ReconLine[]; invoiced_total: string; stated_total: string; freight_invoiced: string; freight_payable: string;
  payable_total: string; disputed_total: string; credit_notes_verified: string; disputed_unresolved: string; approved_amount: string;
  approvable_now: string; flags: { code: string; message: string }[]; procurement_status: string;
};
export type CreditNoteT = {
  id: number; number: string; supplier: SupplierBrief; po_id: number; invoice_id: number; replacement_case_id: number | null; po_line_no: number;
  quantity: string; unit_price: string; tax_percent: string; amount_requested: string; reason: string; status: string;
  supplier_credit_note_no: string | null; credit_note_date: string | null; amount_received: string | null; requested_at: string; recorded_at: string | null;
};
export type Invoice = {
  id: number; number: string; supplier: SupplierBrief; po_id: number; po_number: string | null; supplier_invoice_no: string; invoice_date: string;
  currency: string; freight: string; stated_total: string; status: string; payment_status: string; approved_amount: string; paid_amount: string;
  notes: string | null; attachment_name: string | null; recorded_by_id: number; recorded_at: string; rejected_reason: string | null;
  lines: { id: number; po_line_no: number; quantity: string; unit_price: string; tax_percent: string }[];
  disputed_total: string | null; payable_total: string | null;
};
export type InvoiceDetail = Invoice & {
  reconciliation: Reconciliation;
  approvals: { id: number; amount: string; held_amount: string; note: string | null; approved_by_id: number; approver_name: string | null; approved_at: string }[];
  payments: { id: number; amount: string; paid_on: string; reference: string; recorded_at: string }[];
  credit_notes: CreditNoteT[];
};

// ---- Phase 5: supplier performance, rating overrides, reports ----
export type Grade = "A" | "B" | "C" | "D" | "NOT_RATED";
export type PerfSummary = {
  calculated_grade: Grade; calculated_score: string | null; effective_grade: Grade; effective_score: string | null; overridden: boolean;
  override: { grade: Grade; reason: string; valid_until: string | null; by?: string; by_id: number; at: string | null; calculated_grade_at_override: Grade; calculated_changed_since: boolean } | null;
  delivery_score: string | null; quality_score: string | null; price_score: string | null; responsiveness_score: string | null;
  avg_days_late: string | null; pos_evaluated: number; lots_inspected: number; calculated_at: string | null; performance_id: number | null;
};
export type SupplierRating = PerfSummary & { supplier_id: number; supplier_code: string; legal_name: string };
export type PerfSnapshot = {
  id: number; calculated_at: string; trigger: string; grade: Grade; score: string | null;
  delivery_score: string | null; quality_score: string | null; price_score: string | null; responsiveness_score: string | null;
  window_start?: string; window_end?: string; formula_version?: string; weights?: Record<string, number>;
  metrics?: Record<string, Record<string, string | number | null>> & { not_scored?: Record<string, string> };
};
export type PerfDetail = {
  supplier_id: number; supplier_code: string; formula_version: string; summary: PerfSummary; latest: PerfSnapshot | null; history: PerfSnapshot[];
  overrides: { id: number; override_grade: Grade | null; calculated_grade: Grade; calculated_score: string | null; reason: string; valid_until: string | null; created_by: string | null; created_at: string }[];
  explanation: { id: number; performance_id: number; explanation: { summary: string; strengths: string[]; concerns: string[] }; source: string; ai_model: string | null; ai_note: string | null; created_at: string } | null;
};
export type ReportColumn = { key: string; label: string; type: string };
export type Report = {
  name: string; title: string; generated_at: string;
  kpis: { key: string; label: string; value: number | string; unit: string | null; tone: "amber" | "red" | "green" | null; href: string | null }[];
  tables: { key: string; title: string; columns: ReportColumn[]; rows: Record<string, string | number | boolean | null>[]; note: string | null }[];
};
