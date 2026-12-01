from datetime import date, datetime
from decimal import Decimal
from typing import Any, Generic, TypeVar

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from app.models import Channel, FulfilmentPreference, Priority, StockStatus, SupplierStatus

T = TypeVar("T")


class ORM(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class Page(BaseModel, Generic[T]):
    items: list[T]
    total: int
    limit: int
    offset: int


class ReasonIn(BaseModel):
    reason: str = Field(min_length=1, max_length=1000)


# ---------- auth / users ----------
class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"


class RoleBrief(ORM):
    code: str
    name: str


class UserOut(ORM):
    id: int
    email: str
    full_name: str
    employee_code: str | None
    is_active: bool
    must_change_password: bool = False
    last_login_at: datetime | None
    roles: list[RoleBrief]


class MeOut(UserOut):
    permissions: list[str]


class UserCreate(BaseModel):
    email: EmailStr
    full_name: str = Field(min_length=1, max_length=150)
    employee_code: str | None = Field(default=None, max_length=50)
    password: str = Field(min_length=10, max_length=200)
    role_codes: list[str] = Field(min_length=1)


class UserUpdate(BaseModel):
    full_name: str | None = Field(default=None, max_length=150)
    is_active: bool | None = None
    role_codes: list[str] | None = None
    reason: str | None = None


class PasswordReset(BaseModel):
    new_password: str = Field(min_length=10, max_length=200)


class ForgotPassword(BaseModel):
    # Plain string: the answer is the same for any input, and existing accounts may use
    # domains EmailStr rejects (e.g. *.local in dev).
    email: str = Field(min_length=3, max_length=255)


class PasswordResetWithToken(BaseModel):
    token: str = Field(min_length=1, max_length=2000)
    new_password: str = Field(min_length=10, max_length=200)


class PasswordChange(BaseModel):
    current_password: str
    new_password: str = Field(min_length=10, max_length=200)


class PermissionOut(ORM):
    code: str
    description: str


class RoleOut(ORM):
    code: str
    name: str
    description: str | None
    permissions: list[PermissionOut]


class RolePermissionsIn(BaseModel):
    permission_codes: list[str]
    reason: str = Field(min_length=1)


# ---------- org ----------
class FacilityIn(BaseModel):
    code: str = Field(min_length=1, max_length=30)
    name: str = Field(min_length=1, max_length=150)
    address: str | None = None


class FacilityUpdate(BaseModel):
    name: str | None = None
    address: str | None = None
    is_active: bool | None = None


class FacilityOut(ORM):
    id: int
    code: str
    name: str
    address: str | None
    is_active: bool


class WarehouseIn(BaseModel):
    code: str = Field(min_length=1, max_length=30)
    name: str = Field(min_length=1, max_length=150)
    facility_id: int


class WarehouseUpdate(BaseModel):
    name: str | None = None
    is_active: bool | None = None


class WarehouseOut(ORM):
    id: int
    code: str
    name: str
    facility_id: int
    is_active: bool
    facility: FacilityOut


# ---------- materials ----------
class BarcodeOut(ORM):
    id: int
    barcode: str
    symbology: str
    source: str
    is_primary: bool
    is_active: bool
    created_at: datetime


class MaterialIn(BaseModel):
    code: str = Field(min_length=1, max_length=50)
    name: str = Field(min_length=1, max_length=200)
    category: str = Field(min_length=1, max_length=80)
    uom: str = Field(min_length=1, max_length=20)
    description: str | None = None
    specifications: dict[str, Any] = Field(default_factory=dict)
    barcode: str | None = Field(default=None, max_length=128)
    generate_barcode: bool = False
    is_critical: bool = False


class MaterialUpdate(BaseModel):
    version: int
    reason: str = Field(min_length=1)
    name: str | None = Field(default=None, max_length=200)
    category: str | None = Field(default=None, max_length=80)
    uom: str | None = Field(default=None, max_length=20)
    description: str | None = None
    specifications: dict[str, Any] | None = None
    is_active: bool | None = None
    is_critical: bool | None = None


class MaterialOut(ORM):
    id: int
    code: str
    name: str
    description: str | None
    category: str
    uom: str
    specifications: dict[str, Any]
    is_active: bool
    is_critical: bool
    version: int
    created_at: datetime
    updated_at: datetime
    barcodes: list[BarcodeOut]


class BarcodeIn(BaseModel):
    barcode: str | None = Field(
        default=None, max_length=128, description="Existing barcode to map; omit to generate one"
    )
    symbology: str = "CODE128"
    is_primary: bool = False


# ---------- inventory ----------
class MaterialBrief(ORM):
    id: int
    code: str
    name: str
    uom: str


class WarehouseBrief(ORM):
    id: int
    code: str
    name: str


class BalanceOut(ORM):
    material: MaterialBrief
    warehouse: WarehouseBrief
    stock_status: str
    batch_no: str
    quantity: Decimal
    updated_at: datetime


class StockSummaryRow(BaseModel):
    material: MaterialBrief
    warehouse: WarehouseBrief
    usable: Decimal
    quarantine: Decimal
    rejected: Decimal
    damaged: Decimal


class TxnLineOut(ORM):
    id: int
    material: MaterialBrief
    warehouse: WarehouseBrief
    stock_status: str
    batch_no: str
    quantity: Decimal
    balance_after: Decimal


class TxnOut(ORM):
    id: int
    txn_number: str
    txn_type: str
    reference_type: str | None
    reference_id: str | None
    reason: str | None
    performed_by_id: int
    performed_at: datetime
    reversal_of_id: int | None
    lines: list[TxnLineOut]


class LedgerRow(BaseModel):
    line_id: int
    txn_id: int
    txn_number: str
    txn_type: str
    performed_at: datetime
    performed_by: str
    material: MaterialBrief
    warehouse: WarehouseBrief
    stock_status: str
    batch_no: str
    quantity: Decimal
    balance_after: Decimal
    reference_type: str | None
    reference_id: str | None
    reason: str | None


class Qty(BaseModel):
    quantity: Decimal = Field(gt=0, max_digits=18, decimal_places=4)


class TransferIn(Qty):
    material_id: int
    from_warehouse_id: int
    to_warehouse_id: int
    batch_no: str = ""
    reason: str | None = None


class DamageIn(Qty):
    material_id: int
    warehouse_id: int
    batch_no: str = ""
    reason: str = Field(min_length=1)


class AdjustmentIn(BaseModel):
    material_id: int
    warehouse_id: int
    stock_status: StockStatus = StockStatus.USABLE
    batch_no: str = ""
    quantity_delta: Decimal = Field(max_digits=18, decimal_places=4)
    reason: str = Field(min_length=1)


# ---------- opening stock ----------
class OpeningEntryIn(BaseModel):
    material_id: int
    warehouse_id: int
    batch_no: str = ""
    location: str | None = None


class OpeningCountIn(BaseModel):
    """Physically counted quantity. The reference quantity is deliberately NOT accepted here."""

    counted_quantity: Decimal = Field(ge=0, max_digits=18, decimal_places=4)
    location: str | None = None
    remarks: str | None = None


class OpeningDirectIn(OpeningEntryIn, OpeningCountIn):
    pass


class UserBrief(ORM):
    id: int
    full_name: str


class OpeningEntryOut(ORM):
    id: int
    material: MaterialBrief
    warehouse: WarehouseBrief
    batch_no: str
    location: str | None
    reference_quantity: Decimal | None
    reference_source: str | None
    counted_quantity: Decimal | None
    status: str
    remarks: str | None
    verified_by_id: int | None
    verified_at: datetime | None
    transaction_id: int | None
    created_at: datetime


class ImportReportOut(BaseModel):
    dry_run: bool
    total_rows: int
    created: int
    skipped: list[dict]
    errors: list[dict]
    committed: bool


# ---------- audit ----------
class AuditOut(ORM):
    id: int
    occurred_at: datetime
    actor_id: int | None
    actor_name: str | None = None
    action: str
    entity_type: str
    entity_id: str
    before: dict | None
    after: dict | None
    reason: str | None
    request_id: str | None


# ---------- settings / notifications ----------
class SettingOut(BaseModel):
    key: str
    value: Any
    default: Any
    type: str
    description: str
    constraint: str
    is_default: bool
    updated_at: datetime | None


class SettingIn(BaseModel):
    value: Any
    reason: str = Field(min_length=1)


class NotificationOut(ORM):
    id: int
    kind: str
    title: str
    body: str | None
    link: str | None
    created_at: datetime
    read_at: datetime | None


# ---------- requisitions ----------
class RequisitionIn(BaseModel):
    warehouse_id: int
    material_id: int
    quantity: Decimal = Field(gt=0, max_digits=18, decimal_places=4)
    required_by: date
    priority: Priority = Priority.NORMAL
    fulfilment_preference: FulfilmentPreference = FulfilmentPreference.PARTIAL_ALLOWED
    specification: str | None = Field(default=None, max_length=2000)
    remarks: str | None = Field(default=None, max_length=2000)


class RequisitionModify(BaseModel):
    reason: str = Field(min_length=1)
    quantity: Decimal | None = Field(default=None, gt=0, max_digits=18, decimal_places=4)
    fulfilment_preference: FulfilmentPreference | None = None
    required_by: date | None = None
    priority: Priority | None = None


class NoteIn(BaseModel):
    note: str | None = None


class IssueIn(Qty):
    batch_no: str = ""
    scanned_barcode: str | None = None
    remarks: str | None = None


class FacilityBrief(ORM):
    id: int
    code: str
    name: str


class ShortageBrief(ORM):
    id: int
    number: str
    status: str
    quantity_short: Decimal
    initial_shortage: Decimal
    available_at_creation: Decimal
    requirement_id: int | None = None
    requirement_number: str | None = None


class RequisitionOut(BaseModel):
    id: int
    number: str
    status: str
    material: MaterialBrief
    facility: FacilityBrief
    warehouse: WarehouseBrief
    specification: str | None
    quantity_requested: Decimal
    quantity_reserved: Decimal
    quantity_issued: Decimal
    quantity_remaining: Decimal
    quantity_short: Decimal
    required_by: date
    priority: str
    fulfilment_preference: str
    remarks: str | None
    requested_by: UserBrief
    created_at: datetime
    approved_at: datetime | None
    approval_note: str | None
    close_reason: str | None
    can_issue_now: bool
    shortage: ShortageBrief | None


class AvailabilityRow(BaseModel):
    warehouse: WarehouseBrief
    on_hand: Decimal
    reserved: Decimal
    available: Decimal


# ---------- procurement ----------
class RequirementLineOut(BaseModel):
    id: int
    requisition_id: int
    requisition_number: str
    facility_code: str
    requested_by: str
    required_by: date
    priority: str
    shortage_number: str
    shortage_status: str
    quantity_short: Decimal
    added_in_version: int
    added_at: datetime
    active: bool


class RequirementOut(BaseModel):
    id: int
    number: str
    status: str
    material: MaterialBrief
    window_opened_at: datetime
    window_closes_at: datetime
    finalised_at: datetime | None
    shortage_quantity: Decimal
    adjusted_quantity: Decimal | None
    adjustment_reason: str | None
    procurement_quantity: Decimal
    version: int
    parent_requirement_id: int | None
    cancel_reason: str | None
    created_at: datetime
    line_count: int
    waiting_demand: Decimal
    latest_rfq_id: int | None
    latest_rfq_number: str | None
    latest_rfq_quantity: Decimal | None
    rfq_revision_needed: bool


class RequirementDetailOut(RequirementOut):
    lines: list[RequirementLineOut]
    waiting_shortages: list[ShortageBrief]


class RequirementVersionOut(ORM):
    id: int
    version: int
    event: str
    snapshot: dict
    reason: str | None
    created_by_id: int | None
    created_at: datetime


class AdjustQtyIn(BaseModel):
    quantity: Decimal | None = Field(default=None, ge=0, max_digits=18, decimal_places=4)
    reason: str = Field(min_length=1)


class ShortageOut(BaseModel):
    id: int
    number: str
    status: str
    material: MaterialBrief
    requisition_id: int
    requisition_number: str
    facility_code: str
    quantity_requested: Decimal
    available_at_creation: Decimal
    initial_shortage: Decimal
    quantity_short: Decimal
    requirement_id: int | None
    requirement_number: str | None
    created_at: datetime


# ---------- suppliers ----------
class SupplierContactIn(BaseModel):
    name: str = Field(min_length=1, max_length=150)
    designation: str | None = None
    email: str | None = None
    phone: str | None = None
    whatsapp: str | None = None
    preferred_channel: Channel = Channel.EMAIL
    is_primary: bool = False


class SupplierContactUpdate(BaseModel):
    reason: str | None = None
    name: str | None = None
    designation: str | None = None
    email: str | None = None
    phone: str | None = None
    whatsapp: str | None = None
    preferred_channel: Channel | None = None
    is_primary: bool | None = None
    is_active: bool | None = None


class VerifyContactIn(BaseModel):
    method: str = Field(min_length=1)
    approve: bool = True


class SupplierContactOut(ORM):
    id: int
    name: str
    designation: str | None
    email: str | None
    phone: str | None
    whatsapp: str | None
    preferred_channel: str
    is_primary: bool
    is_active: bool
    verification_status: str
    verification_method: str | None
    verified_at: datetime | None


class SupplierMaterialIn(BaseModel):
    material_id: int
    supplier_part_no: str | None = None
    lead_time_days: int | None = Field(default=None, ge=0, le=3650)
    min_order_qty: Decimal | None = Field(default=None, gt=0, max_digits=18, decimal_places=4)
    notes: str | None = None


class SupplierMaterialOut(ORM):
    id: int
    material: MaterialBrief
    supplier_part_no: str | None
    lead_time_days: int | None
    min_order_qty: Decimal | None
    notes: str | None


class SupplierBase(BaseModel):
    trade_name: str | None = None
    gstin: str | None = None
    pan: str | None = None
    address: str | None = None
    city: str | None = None
    state: str | None = None
    country: str | None = None
    payment_terms: str | None = None
    currency: str | None = None
    portal_url: str | None = None
    notes: str | None = None


class SupplierIn(SupplierBase):
    code: str | None = Field(default=None, max_length=30)
    legal_name: str = Field(min_length=1, max_length=200)
    country: str = "India"
    currency: str = "INR"


class SupplierUpdate(SupplierBase):
    version: int
    reason: str = Field(min_length=1)
    legal_name: str | None = None
    status: SupplierStatus | None = None
    status_reason: str | None = None


class SupplierOut(ORM):
    id: int
    code: str
    legal_name: str
    trade_name: str | None
    gstin: str | None
    pan: str | None
    address: str | None
    city: str | None
    state: str | None
    country: str
    payment_terms: str | None
    currency: str
    portal_url: str | None
    notes: str | None
    status: str
    status_reason: str | None
    version: int
    created_at: datetime
    contacts: list[SupplierContactOut]
    materials: list[SupplierMaterialOut]


class SupplierSuggestion(BaseModel):
    supplier_id: int
    code: str
    name: str
    mapped: bool
    lead_time_days: int | None
    min_order_qty: Decimal | None
    rfqs_invited: int
    rfqs_responded: int
    is_new: bool
    default_contact_id: int | None
    default_channel: str | None
    contact_verified: bool


# ---------- RFQs / communications ----------
class RecipientIn(BaseModel):
    supplier_id: int
    contact_id: int | None = None
    channel: Channel | None = None


class RfqIn(BaseModel):
    requirement_id: int
    recipients: list[RecipientIn] = Field(min_length=1)
    quantity: Decimal | None = Field(default=None, gt=0, max_digits=18, decimal_places=4)
    response_due_at: datetime | None = None
    notes: str | None = None
    specification: str | None = None
    delivery_location: str | None = None
    revision_of_id: int | None = None


class SupplierBrief(ORM):
    id: int
    code: str
    legal_name: str


class ContactBrief(ORM):
    id: int
    name: str
    email: str | None
    phone: str | None
    whatsapp: str | None
    verification_status: str


class RecipientOut(ORM):
    id: int
    supplier: SupplierBrief
    contact: ContactBrief | None
    channel: str
    send_status: str
    send_error: str | None
    sent_at: datetime | None
    follow_up_due_at: datetime | None
    reminder_count: int
    last_reminder_at: datetime | None
    response_status: str
    responded_at: datetime | None


class RfqOut(ORM):
    id: int
    number: str
    requirement_id: int
    requirement_version: int
    revision_of_id: int | None
    material: MaterialBrief
    quantity: Decimal
    specification: str | None
    delivery_location: str | None
    required_by: date | None
    response_due_at: datetime
    notes: str | None
    status: str
    created_at: datetime
    sent_at: datetime | None
    closed_at: datetime | None
    recipients: list[RecipientOut]


class AttachmentOut(ORM):
    id: int
    filename: str
    content_type: str
    size_bytes: int
    sha256: str
    created_at: datetime


class CommunicationOut(ORM):
    id: int
    supplier: SupplierBrief | None
    contact_id: int | None
    rfq_id: int | None
    direction: str
    channel: str
    kind: str
    sender: str | None
    recipient: str | None
    subject: str | None
    body: str | None
    occurred_at: datetime
    identity_status: str
    identity_note: str | None
    verified_at: datetime | None
    recorded_by_id: int | None
    extra: dict
    attachments: list[AttachmentOut]


class InboundIn(BaseModel):
    channel: Channel
    sender: str = Field(min_length=1, max_length=254)
    body: str | None = None
    subject: str | None = None
    message_id: str | None = Field(default=None, max_length=200)
    occurred_at: datetime | None = None


class VerifyCommIn(BaseModel):
    approve: bool
    note: str = Field(min_length=1)
    supplier_id: int | None = None
    contact_id: int | None = None
    rfq_id: int | None = None


class LinkRfqIn(BaseModel):
    rfq_id: int


# ---------- quotations ----------
class QuotationItemIn(BaseModel):
    material_id: int | None = None
    description: str | None = None
    specification_offered: str | None = None
    uom: str | None = Field(default=None, max_length=20)
    quantity_offered: Decimal | None = Field(default=None, ge=0, max_digits=18, decimal_places=4)
    unit_price: Decimal | None = Field(default=None, ge=0, max_digits=18, decimal_places=4)
    tax_percent: Decimal | None = Field(default=None, ge=0, le=100)
    quoted_line_total: Decimal | None = Field(default=None, ge=0)
    moq: Decimal | None = Field(default=None, ge=0)
    delivery_days: int | None = Field(default=None, ge=0, le=3650)
    complies_with_spec: bool | None = None
    deviation_note: str | None = None


class QuotationHeaderIn(BaseModel):
    supplier_reference: str | None = Field(default=None, max_length=100)
    quote_date: date | None = None
    valid_until: date | None = None
    currency: str | None = Field(default=None, max_length=3)
    payment_terms: str | None = Field(default=None, max_length=200)
    payment_days: int | None = Field(default=None, ge=0, le=365)
    delivery_days: int | None = Field(default=None, ge=0, le=3650)
    delivery_date: date | None = None
    freight: Decimal | None = Field(default=None, ge=0)
    quality_compliance: str | None = None
    notes: str | None = None
    declined: bool | None = None


class QuotationManualIn(QuotationHeaderIn):
    rfq_id: int
    supplier_id: int
    communication_id: int | None = None
    items: list[QuotationItemIn] = Field(default_factory=list)


class QuotationUpdateIn(QuotationHeaderIn):
    row_version: int
    items: list[QuotationItemIn] | None = None
    reason: str | None = None


class ExtractIn(BaseModel):
    communication_id: int
    attachment_ids: list[int] | None = None
    rfq_id: int | None = None


class ValidateQuotationIn(BaseModel):
    note: str | None = None
    acknowledge_warnings: bool = False


class QuotationItemOut(ORM):
    id: int
    line_no: int
    material_id: int | None
    description: str | None
    specification_offered: str | None
    uom: str | None
    quantity_offered: Decimal | None
    unit_price: Decimal | None
    tax_percent: Decimal | None
    quoted_line_total: Decimal | None
    moq: Decimal | None
    delivery_days: int | None
    complies_with_spec: bool | None
    deviation_note: str | None


class QuotationDocOut(ORM):
    id: int
    attachment: AttachmentOut


class QuotationOut(ORM):
    id: int
    number: str
    requirement_id: int
    rfq_id: int | None
    supplier: SupplierBrief
    communication_id: int | None
    revision_of_id: int | None
    revision_no: int
    status: str
    supplier_reference: str | None
    quote_date: date | None
    valid_until: date | None
    currency: str
    payment_terms: str | None
    payment_days: int | None
    delivery_days: int | None
    delivery_date: date | None
    freight: Decimal | None
    quality_compliance: str | None
    notes: str | None
    declined: bool
    after_confirmation: bool
    extraction_method: str
    extraction_model: str | None
    extraction_error: str | None
    flags: list[dict]
    created_at: datetime
    validated_by_id: int | None
    validated_at: datetime | None
    validation_note: str | None
    rejected_reason: str | None
    row_version: int
    items: list[QuotationItemOut]
    documents: list[QuotationDocOut]


class QuotationDetailOut(QuotationOut):
    extraction: dict
    requirement_number: str
    material: MaterialBrief
    requested_quantity: Decimal
    rfq_number: str | None


# ---------- recommendations / proposals ----------
class RecommendationOut(ORM):
    id: int
    requirement_id: int
    requirement_version: int
    quantity_needed: Decimal
    scenario: str
    scenario_reasons: list
    weights: dict
    candidates: list
    options: list
    recommended_option: int | None
    risks: list
    missing_information: list
    explanation: dict
    explanation_source: str
    ai_model: str | None
    ai_note: str | None
    created_by_id: int | None
    created_at: datetime


class ProposalLineIn(BaseModel):
    quotation_item_id: int
    quantity: Decimal = Field(gt=0, max_digits=18, decimal_places=4)


class ProposalIn(BaseModel):
    requirement_id: int
    lines: list[ProposalLineIn] = Field(min_length=1)
    recommendation_id: int | None = None
    override_note: str | None = None
    shortfall_reason: str | None = None
    note: str | None = None


class DecisionIn(BaseModel):
    approve: bool
    note: str | None = None


class ProposalLineOut(ORM):
    id: int
    quotation_id: int
    quotation_item_id: int
    supplier: SupplierBrief
    quantity: Decimal
    unit_price: Decimal
    tax_percent: Decimal
    value: Decimal


class ApprovalOut(ORM):
    id: int
    approver_id: int
    approver_name: str | None = None
    approver_level: int
    required_level: int
    value: Decimal
    decision: str
    note: str | None
    decided_at: datetime


class ProposalOut(BaseModel):
    id: int
    number: str
    requirement_id: int
    requirement_number: str
    material: MaterialBrief
    requirement_quantity: Decimal
    allocated_quantity: Decimal
    shortfall_reason: str | None
    recommendation_id: int | None
    recommended_option: int | None
    follows_recommendation: bool | None
    override_note: str | None
    total_value: Decimal
    currency: str
    required_level: int
    status: str
    submitted_by_id: int
    submitted_by_name: str
    submitted_at: datetime
    note: str | None
    decided_at: datetime | None
    withdrawn_reason: str | None
    lines: list[ProposalLineOut]
    approvals: list[ApprovalOut]
    purchase_orders: list[dict] = []
    can_approve: bool = False


# ---------- purchase orders ----------
class PoItemOut(ORM):
    id: int
    line_no: int
    material: MaterialBrief
    description: str | None
    uom: str
    quantity: Decimal
    unit_price: Decimal
    tax_percent: Decimal
    line_subtotal: Decimal
    line_tax: Decimal


class PoRevisionOut(ORM):
    id: int
    revision: int
    quotation_id: int
    currency: str
    payment_terms: str | None
    delivery_date: date | None
    delivery_location: str | None
    subtotal: Decimal
    tax_total: Decimal
    freight: Decimal
    total: Decimal
    terms_hash: str
    reason: str | None
    amendment_id: int | None
    created_by_id: int
    created_at: datetime
    items: list[PoItemOut]


class AmendmentOut(ORM):
    id: int
    po_id: int
    base_revision: int
    proposed: dict
    old_total: Decimal
    new_total: Decimal
    reason: str
    supplier_agreement_ref: str
    required_level: int
    status: str
    requested_by_id: int
    requested_at: datetime
    decided_at: datetime | None
    approvals: list[ApprovalOut]


class PoOut(ORM):
    id: int
    number: str
    proposal_id: int
    requirement_id: int
    supplier: SupplierBrief
    status: str
    current_revision: int
    send_channel: str | None
    send_status: str | None
    send_error: str | None
    sent_at: datetime | None
    created_at: datetime
    cancelled_at: datetime | None
    cancel_reason: str | None
    total: Decimal | None = None
    material: MaterialBrief | None = None
    requirement_number: str | None = None


class PoDetailOut(PoOut):
    revisions: list[PoRevisionOut]
    amendments: list[AmendmentOut] = []
    terms_intact: bool = True
    proposal_number: str | None = None


class AmendmentItemIn(BaseModel):
    line_no: int
    quantity: Decimal | None = Field(default=None, gt=0, max_digits=18, decimal_places=4)
    unit_price: Decimal | None = Field(default=None, ge=0, max_digits=18, decimal_places=4)
    tax_percent: Decimal | None = Field(default=None, ge=0, le=100)


class AmendmentIn(BaseModel):
    reason: str = Field(min_length=1)
    supplier_agreement_ref: str = Field(min_length=1)
    payment_terms: str | None = None
    delivery_date: date | None = None
    freight: Decimal | None = Field(default=None, ge=0)
    items: list[AmendmentItemIn] = Field(default_factory=list)


# ---------- receipts / quality ----------
class WarehouseMini(ORM):
    id: int
    code: str
    name: str


class ReceiptLineIn(BaseModel):
    po_line_no: int = 1
    quantity: Decimal = Field(gt=0, max_digits=18, decimal_places=4)
    batch_no: str | None = Field(default=None, max_length=80)


class ReceiptIn(BaseModel):
    po_id: int
    warehouse_id: int
    delivery_date: date
    lines: list[ReceiptLineIn] = Field(min_length=1)
    supplier_delivery_ref: str | None = Field(default=None, max_length=100)
    vehicle_ref: str | None = Field(default=None, max_length=50)
    notes: str | None = None


class ReplacementReceiptIn(BaseModel):
    warehouse_id: int | None = None
    delivery_date: date
    quantity: Decimal = Field(gt=0, max_digits=18, decimal_places=4)
    batch_no: str | None = Field(default=None, max_length=80)
    supplier_delivery_ref: str | None = Field(default=None, max_length=100)
    notes: str | None = None


class InspectionLineIn(BaseModel):
    line_id: int
    quantity_accepted: Decimal = Field(ge=0, max_digits=18, decimal_places=4)
    quantity_rejected: Decimal = Field(ge=0, max_digits=18, decimal_places=4)
    rejection_reason: str | None = None


class InspectionIn(BaseModel):
    lines: list[InspectionLineIn] = Field(min_length=1)
    notes: str | None = None
    checks: dict[str, Any] = Field(default_factory=dict)


class ReceiptLineOut(ORM):
    id: int
    po_line_no: int
    material: MaterialBrief
    batch_no: str
    quantity_received: Decimal
    quantity_accepted: Decimal | None
    quantity_rejected: Decimal | None
    rejection_reason: str | None


class EvidenceOut(ORM):
    id: int
    filename: str
    content_type: str
    size_bytes: int
    sha256: str
    created_at: datetime


class InspectionOut(ORM):
    id: int
    number: str
    result: str
    notes: str | None
    checks: dict
    inspector_id: int
    inspector_name: str | None = None
    inspected_at: datetime
    evidence: list[EvidenceOut]


class ReceiptOut(ORM):
    id: int
    number: str
    kind: str
    po_id: int
    po_number: str | None = None
    po_revision: int
    replacement_case_id: int | None
    supplier: SupplierBrief
    warehouse: WarehouseMini
    delivery_date: date
    supplier_delivery_ref: str | None
    vehicle_ref: str | None
    notes: str | None
    status: str
    received_by_id: int
    received_by_name: str | None = None
    received_at: datetime
    cancel_reason: str | None
    lines: list[ReceiptLineOut]
    inspection: InspectionOut | None


class CommitmentIn(BaseModel):
    resolution: str = Field(pattern="^(REPLACEMENT|REFUND)$")
    supplier_commitment: str = Field(min_length=1)
    quantity_promised: Decimal | None = Field(default=None, gt=0, max_digits=18, decimal_places=4)
    deadline: date | None = None


class ExtendIn(BaseModel):
    deadline: date
    reason: str = Field(min_length=1)


class ReturnIn(BaseModel):
    quantity: Decimal = Field(gt=0, max_digits=18, decimal_places=4)
    note: str = Field(min_length=1)


class CloseCaseIn(BaseModel):
    note: str = Field(min_length=1)
    create_requirement: bool = True


class ShortCloseIn(BaseModel):
    reason: str = Field(min_length=1)
    create_requirement: bool = True


class CaseEventOut(ORM):
    id: int
    event: str
    data: dict
    note: str | None
    actor_id: int | None
    created_at: datetime


class CaseOut(ORM):
    id: int
    number: str
    po_id: int
    po_number: str | None = None
    po_line_no: int
    supplier: SupplierBrief
    material: MaterialBrief
    warehouse_id: int
    batch_no: str
    quantity_rejected: Decimal
    rejection_reason: str | None
    resolution: str | None
    quantity_promised: Decimal | None
    deadline: date | None
    supplier_commitment: str | None
    quantity_replaced: Decimal
    quantity_returned: Decimal
    quantity_written_off: Decimal
    quantity_outstanding: Decimal
    shortfall_requirement_id: int | None
    status: str
    escalated_at: datetime | None
    created_at: datetime
    closed_at: datetime | None
    close_note: str | None
    row_version: int
    events: list[CaseEventOut]


# ---------- invoices ----------
class InvoiceLineIn(BaseModel):
    po_line_no: int = 1
    quantity: Decimal = Field(gt=0, max_digits=18, decimal_places=4)
    unit_price: Decimal = Field(ge=0, max_digits=18, decimal_places=4)
    tax_percent: Decimal = Field(default=Decimal(0), ge=0, le=100)


class InvoiceIn(BaseModel):
    po_id: int
    supplier_invoice_no: str = Field(min_length=1, max_length=60)
    invoice_date: date
    lines: list[InvoiceLineIn] = Field(min_length=1)
    stated_total: Decimal = Field(ge=0)
    freight: Decimal = Field(default=Decimal(0), ge=0)
    notes: str | None = None


class PaymentIn(BaseModel):
    amount: Decimal = Field(gt=0)
    paid_on: date
    reference: str = Field(min_length=1, max_length=100)


class CreditNoteRequestIn(BaseModel):
    po_line_no: int = 1
    quantity: Decimal = Field(gt=0, max_digits=18, decimal_places=4)
    reason: str = Field(min_length=1)


class CreditNoteRecordIn(BaseModel):
    supplier_credit_note_no: str = Field(min_length=1, max_length=60)
    credit_note_date: date
    amount: Decimal = Field(ge=0)


class InvoiceLineOut(ORM):
    id: int
    po_line_no: int
    quantity: Decimal
    unit_price: Decimal
    tax_percent: Decimal


class CreditNoteOut(ORM):
    id: int
    number: str
    supplier: SupplierBrief
    po_id: int
    invoice_id: int
    replacement_case_id: int | None
    po_line_no: int
    quantity: Decimal
    unit_price: Decimal
    tax_percent: Decimal
    amount_requested: Decimal
    reason: str
    status: str
    supplier_credit_note_no: str | None
    credit_note_date: date | None
    amount_received: Decimal | None
    requested_at: datetime
    recorded_at: datetime | None


class InvoiceApprovalOut(ORM):
    id: int
    amount: Decimal
    held_amount: Decimal
    note: str | None
    approved_by_id: int
    approver_name: str | None = None
    approved_at: datetime


class PaymentOut(ORM):
    id: int
    amount: Decimal
    paid_on: date
    reference: str
    recorded_at: datetime


class InvoiceOut(ORM):
    id: int
    number: str
    supplier: SupplierBrief
    po_id: int
    po_number: str | None = None
    supplier_invoice_no: str
    invoice_date: date
    currency: str
    freight: Decimal
    stated_total: Decimal
    status: str
    payment_status: str
    approved_amount: Decimal
    paid_amount: Decimal
    notes: str | None
    attachment_name: str | None
    recorded_by_id: int
    recorded_at: datetime
    rejected_reason: str | None
    lines: list[InvoiceLineOut]
    disputed_total: Decimal | None = None
    payable_total: Decimal | None = None


class InvoiceDetailOut(InvoiceOut):
    reconciliation: dict
    approvals: list[InvoiceApprovalOut]
    payments: list[PaymentOut]
    credit_notes: list[CreditNoteOut]
