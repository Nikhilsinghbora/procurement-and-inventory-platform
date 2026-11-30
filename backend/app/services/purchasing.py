"""Purchase proposals, value-based approvals, purchase orders and amendments (FR-10, FR-11).

Controls
* Every purchase needs a human approval by someone other than the submitter, at the approval
  level required by its value (configurable band, PENDING Apex sign-off).
* Approval re-checks everything that could have changed since submission: requirement status and
  quantity, quotation validity / supersession. Stale proposals cannot be approved.
* Approval generates one PO per supplier. PO commercial terms are written once into append-only
  revision rows; a SHA-256 of the terms is stored so any tampering is detectable.
* Post-confirmation changes need a formal amendment (reason + supplier agreement reference),
  approved by a different authorised person at the level required by the new value.
"""

import hashlib
import json
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import Conflict, DomainError, Forbidden, NotFound
from app.core.rbac import APPROVAL_LEVELS, P
from app.models import (
    AmendmentStatus,
    ApprovalDecision,
    Channel,
    CommKind,
    ContactVerification,
    Direction,
    IdentityStatus,
    PoStatus,
    ProcurementRequirement,
    ProposalStatus,
    PurchaseApproval,
    PurchaseOrder,
    PurchaseOrderAmendment,
    PurchaseOrderItem,
    PurchaseOrderRevision,
    PurchaseProposal,
    PurchaseProposalLine,
    PurchaseRecommendation,
    QuotationItem,
    QuotationStatus,
    RequirementStatus,
    RfqStatus,
    SendStatus,
    SupplierCommunication,
    User,
)
from app.models.purchasing import Quotation
from app.services import audit, availability, messaging, procurement
from app.services import settings as settings_svc
from app.services.ledger import to_qty
from app.services.notify import notify, users_with_permission

PROPOSABLE = (RequirementStatus.FINALISED.value, RequirementStatus.RFQ_IN_PROGRESS.value)


def _now() -> datetime:
    return datetime.now(UTC)


def _money(v: Decimal) -> Decimal:
    return v.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _reason(text: str | None, what: str) -> str:
    if not text or not text.strip():
        raise DomainError("reason_required", f"A reason is required for {what}")
    return text.strip()


def user_level(user: User) -> int:
    codes = user.permission_codes
    return max((lvl for lvl, p in APPROVAL_LEVELS.items() if p.value in codes), default=0)


def required_level(db: Session, value: Decimal) -> int:
    limit = Decimal(int(settings_svc.get(db, "purchase.approval_l1_max_value")))
    return 1 if value <= limit else 2


def approvers_for(db: Session, level: int) -> list[int]:
    ids: set[int] = set()
    for lvl, perm in APPROVAL_LEVELS.items():
        if lvl >= level:
            ids.update(users_with_permission(db, perm.value))
    return sorted(ids)


def pending_proposal(db: Session, requirement_id: int) -> PurchaseProposal | None:
    return db.scalars(
        select(PurchaseProposal).where(
            PurchaseProposal.requirement_id == requirement_id,
            PurchaseProposal.status == ProposalStatus.PENDING_APPROVAL.value,
        )
    ).first()


def assert_no_pending_proposal(db: Session, req: ProcurementRequirement) -> None:
    """Called by requirement reopen/adjust/cancel: a pending proposal must be withdrawn first."""
    p = pending_proposal(db, req.id)
    if p is not None:
        raise Conflict(
            "proposal_pending",
            f"{p.number} is awaiting approval for {req.number}; withdraw it first",
        )


# ---------------------------------------------------------------- proposals
def _lock_requirement(db: Session, requirement_id: int) -> ProcurementRequirement:
    req = db.get(ProcurementRequirement, requirement_id)
    if req is None:
        raise NotFound("requirement_not_found", "Procurement requirement not found")
    availability.lock_materials(db, [req.material_id])
    return db.execute(
        select(ProcurementRequirement)
        .where(ProcurementRequirement.id == requirement_id)
        .with_for_update(of=ProcurementRequirement)
        .execution_options(populate_existing=True)
    ).scalar_one()


def _check_quote_usable(q: Quotation, req: ProcurementRequirement) -> None:
    if q.requirement_id != req.id:
        raise DomainError("quotation_mismatch", f"{q.number} is not for {req.number}")
    if q.status != QuotationStatus.VALIDATED.value:
        raise Conflict(
            "quotation_not_valid",
            f"{q.number} is {q.status}; only the current validated quotation can be used",
        )
    if q.after_confirmation or q.declined:
        raise DomainError("quotation_not_usable", f"{q.number} cannot be used for this purchase")
    if q.valid_until is not None and q.valid_until < date.today():
        raise Conflict(
            "quotation_expired",
            f"{q.number} expired on {q.valid_until}; request a revised quotation",
        )


def _line_value(qty: Decimal, price: Decimal, tax: Decimal) -> Decimal:
    return _money(qty * price * (1 + tax / 100))


def submit(
    db: Session,
    *,
    actor: User,
    requirement_id: int,
    lines: list[dict],
    recommendation_id: int | None = None,
    override_note: str | None = None,
    shortfall_reason: str | None = None,
    note: str | None = None,
) -> PurchaseProposal:
    req = _lock_requirement(db, requirement_id)
    if req.status not in PROPOSABLE:
        raise Conflict("invalid_status", f"{req.number} is {req.status}")
    if pending_proposal(db, req.id) is not None:
        raise Conflict("proposal_pending", f"A proposal for {req.number} is already pending")
    if not lines:
        raise DomainError("no_lines", "Allocate quantity to at least one supplier")
    need = req.procurement_quantity
    seen: set[int] = set()
    built: list[PurchaseProposalLine] = []
    total = Decimal(0)
    freight_quotes: dict[int, Decimal] = {}
    for ln in lines:
        item = db.get(QuotationItem, ln["quotation_item_id"])
        if item is None:
            raise NotFound("quotation_item_not_found", "Quotation line not found")
        if item.id in seen:
            raise DomainError("duplicate_line", "Each quotation line can be allocated once")
        seen.add(item.id)
        q = item.quotation
        _check_quote_usable(q, req)
        if item.material_id != req.material_id:
            raise DomainError("invalid_material", "Line is not for the requirement's material")
        qty = to_qty(ln["quantity"])
        if qty <= 0:
            raise DomainError("invalid_quantity", "Allocated quantity must be positive")
        if item.unit_price is None or item.quantity_offered is None:
            raise DomainError("quotation_incomplete", f"{q.number} has no price/quantity")
        if qty > item.quantity_offered:
            raise DomainError(
                "exceeds_offer",
                f"{q.supplier.code} offered {item.quantity_offered.normalize():f}; "
                f"cannot allocate {qty.normalize():f}",
            )
        if item.moq is not None and qty < item.moq:
            raise DomainError(
                "below_moq",
                f"{q.supplier.code} minimum order is {item.moq.normalize():f}",
            )
        tax = item.tax_percent or Decimal(0)
        value = _line_value(qty, item.unit_price, tax)
        total += value
        freight_quotes[q.id] = q.freight or Decimal(0)
        built.append(
            PurchaseProposalLine(
                quotation_id=q.id,
                quotation_item_id=item.id,
                supplier_id=q.supplier_id,
                quantity=qty,
                unit_price=item.unit_price,
                tax_percent=tax,
                value=value,
            )
        )
    total += sum(freight_quotes.values(), Decimal(0))
    allocated = sum((b.quantity for b in built), Decimal(0))
    if allocated > need:
        raise DomainError(
            "over_allocation",
            f"Allocated {allocated.normalize():f} exceeds the requirement "
            f"{need.normalize():f}; adjust the requirement quantity first (e.g. pack size)",
        )
    if allocated < need and not (shortfall_reason or "").strip():
        raise DomainError(
            "shortfall_reason_required",
            f"{(need - allocated).normalize():f} remains unallocated; record why "
            "(authorised exception) or allocate the full quantity",
        )
    rec = None
    follows = None
    rec_option = None
    if recommendation_id is not None:
        rec = db.get(PurchaseRecommendation, recommendation_id)
        if rec is None or rec.requirement_id != req.id:
            raise DomainError(
                "invalid_recommendation", "Recommendation is not for this requirement"
            )
        rec_option = rec.recommended_option
        if rec_option is not None:
            want = sorted(
                (a["quotation_item_id"], Decimal(a["quantity"]))
                for a in rec.options[rec_option]["allocations"]
            )
            got = sorted((b.quotation_item_id, b.quantity) for b in built)
            follows = want == got
    override_note = (override_note or "").strip() or None
    if (
        follows is False
        and override_note is None
        and settings_svc.get(db, "purchase.override_justification_required")
    ):
        raise DomainError(
            "override_note_required",
            "Your allocation differs from the recommendation; a note is required by policy",
        )
    total = _money(total)
    level = required_level(db, total)
    p = PurchaseProposal(
        requirement_id=req.id,
        requirement_quantity=need,
        allocated_quantity=allocated,
        shortfall_reason=((shortfall_reason or "").strip() or None) if allocated < need else None,
        recommendation_id=rec.id if rec else None,
        recommended_option=rec_option,
        follows_recommendation=follows,
        override_note=override_note,
        total_value=total,
        required_level=level,
        status=ProposalStatus.PENDING_APPROVAL.value,
        submitted_by_id=actor.id,
        note=(note or "").strip() or None,
    )
    db.add(p)
    db.flush()
    for b in built:
        b.proposal_id = p.id
        db.add(b)
    db.flush()
    audit.record(
        db,
        actor=actor,
        action="proposal.submit",
        entity_type="purchase_proposal",
        entity_id=p.id,
        after=_proposal_snapshot(db, p, built),
    )
    notify(
        db,
        approvers_for(db, level),
        kind="approval_requested",
        title=f"Approval needed: {p.number} — {req.material.code}, ₹{total:,.2f}",
        body=f"{req.number}: {len({b.supplier_id for b in built})} supplier(s), level {level} "
        "approval required" + ("" if follows is not False else " — differs from AI recommendation"),
        link=f"/approvals/{p.id}",
        exclude=actor.id,
    )
    db.commit()
    db.refresh(p)
    return p


def _proposal_snapshot(db: Session, p: PurchaseProposal, lines=None) -> dict:
    lines = lines if lines is not None else p.lines
    return {
        "number": p.number,
        "requirement_id": p.requirement_id,
        "total_value": p.total_value,
        "required_level": p.required_level,
        "follows_recommendation": p.follows_recommendation,
        "override_note": p.override_note,
        "shortfall_reason": p.shortfall_reason,
        "lines": [
            {
                "quotation_item_id": b.quotation_item_id,
                "supplier_id": b.supplier_id,
                "quantity": b.quantity,
                "unit_price": b.unit_price,
                "tax_percent": b.tax_percent,
                "value": b.value,
            }
            for b in lines
        ],
    }


def get_proposal(db: Session, proposal_id: int, lock: bool = False) -> PurchaseProposal:
    stmt = select(PurchaseProposal).where(PurchaseProposal.id == proposal_id)
    if lock:
        stmt = stmt.with_for_update(of=PurchaseProposal).execution_options(populate_existing=True)
    p = db.execute(stmt).scalar_one_or_none()
    if p is None:
        raise NotFound("proposal_not_found", "Purchase proposal not found")
    return p


def withdraw(db: Session, *, actor: User, proposal_id: int, reason: str | None):
    reason = _reason(reason, "withdrawing a proposal")
    p = get_proposal(db, proposal_id)
    _lock_requirement(db, p.requirement_id)
    p = get_proposal(db, proposal_id, lock=True)
    if p.status != ProposalStatus.PENDING_APPROVAL.value:
        raise Conflict("invalid_status", f"{p.number} is {p.status}")
    p.status = ProposalStatus.WITHDRAWN.value
    p.withdrawn_reason = reason
    p.decided_at = _now()
    audit.record(
        db,
        actor=actor,
        action="proposal.withdraw",
        entity_type="purchase_proposal",
        entity_id=p.id,
        reason=reason,
    )
    db.commit()
    return p


def _check_approver(actor: User, requester_id: int, level: int) -> int:
    if actor.id == requester_id:
        raise Forbidden("self_approval", "You cannot approve your own request")
    lvl = user_level(actor)
    if lvl < level:
        raise Forbidden(
            "approval_limit_exceeded",
            f"Level {level} approval required; your approval level is {lvl}",
        )
    return lvl


def decide(
    db: Session, *, actor: User, proposal_id: int, approve: bool, note: str | None
) -> PurchaseProposal:
    p = get_proposal(db, proposal_id)
    req = _lock_requirement(db, p.requirement_id)
    p = get_proposal(db, proposal_id, lock=True)
    if p.status != ProposalStatus.PENDING_APPROVAL.value:
        raise Conflict("invalid_status", f"{p.number} is {p.status}")
    lvl = _check_approver(actor, p.submitted_by_id, p.required_level)
    note = (note or "").strip() or None
    if not approve and not note:
        raise DomainError("reason_required", "A reason is required to reject")
    if approve:
        if req.status not in PROPOSABLE:
            raise Conflict("requirement_changed", f"{req.number} is now {req.status}")
        if req.procurement_quantity != p.requirement_quantity:
            raise Conflict(
                "requirement_quantity_changed",
                f"{req.number} quantity changed from {p.requirement_quantity.normalize():f} to "
                f"{req.procurement_quantity.normalize():f} since submission; the proposal must be "
                "withdrawn and resubmitted",
            )
        for ln in p.lines:
            q = db.get(Quotation, ln.quotation_id)
            _check_quote_usable(q, req)
    db.add(
        PurchaseApproval(
            proposal_id=p.id,
            approver_id=actor.id,
            approver_level=lvl,
            required_level=p.required_level,
            value=p.total_value,
            decision=ApprovalDecision.APPROVED.value
            if approve
            else ApprovalDecision.REJECTED.value,
            note=note,
        )
    )
    p.status = ProposalStatus.APPROVED.value if approve else ProposalStatus.REJECTED.value
    p.decided_at = _now()
    audit.record(
        db,
        actor=actor,
        action="proposal.approve" if approve else "proposal.reject",
        entity_type="purchase_proposal",
        entity_id=p.id,
        after={"number": p.number, "status": p.status, "approver_level": lvl},
        reason=note,
    )
    if not approve:
        notify(
            db,
            [p.submitted_by_id],
            kind="proposal_rejected",
            title=f"{p.number} was rejected",
            body=note,
            link=f"/approvals/{p.id}",
        )
        db.commit()
        return p
    pos = _generate_pos(db, p, req, actor)
    from app.services import rfqs

    req.status = RequirementStatus.ORDERED.value
    for rfq in rfqs.open_rfqs(db, req.id):
        if rfq.status == RfqStatus.SENT.value:
            rfq.status = RfqStatus.CLOSED.value
            rfq.closed_at = _now()
    procurement.snapshot(
        db,
        req,
        "ORDERED",
        actor,
        f"{p.number} approved → {', '.join(po.number for po in pos)}",
    )
    notify(
        db,
        [p.submitted_by_id, *users_with_permission(db, P.PO_MANAGE.value)],
        kind="proposal_approved",
        title=f"{p.number} approved — {len(pos)} PO(s) generated",
        body=", ".join(f"{po.number} ({po.supplier.code})" for po in pos),
        link=f"/purchase-orders/{pos[0].id}",
        exclude=actor.id,
    )
    db.commit()
    db.refresh(p)
    return p


# ---------------------------------------------------------------- purchase orders
def _canonical(v):
    """Scale-independent form: Decimal('100.0000') and Decimal('100') hash the same."""
    if isinstance(v, dict):
        return {str(k): _canonical(x) for k, x in v.items()}
    if isinstance(v, list | tuple):
        return [_canonical(x) for x in v]
    if isinstance(v, Decimal):
        return format(v.normalize(), "f")
    return audit._jsonable(v)


def terms_hash(rev: dict) -> str:
    canonical = json.dumps(_canonical(rev), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def _rev_payload(
    *,
    supplier_id: int,
    currency: str,
    payment_terms: str | None,
    delivery_date: date | None,
    delivery_location: str | None,
    freight: Decimal,
    items: list[dict],
) -> dict:
    subtotal = sum((i["line_subtotal"] for i in items), Decimal(0))
    tax = sum((i["line_tax"] for i in items), Decimal(0))
    return {
        "supplier_id": supplier_id,
        "currency": currency,
        "payment_terms": payment_terms,
        "delivery_date": delivery_date,
        "delivery_location": delivery_location,
        "freight": _money(freight),
        "subtotal": _money(subtotal),
        "tax_total": _money(tax),
        "total": _money(subtotal + tax + freight),
        "items": [
            {
                k: i[k]
                for k in (
                    "line_no",
                    "material_id",
                    "uom",
                    "quantity",
                    "unit_price",
                    "tax_percent",
                    "line_subtotal",
                    "line_tax",
                )
            }
            for i in items
        ],
    }


def _item(line_no: int, material, qty: Decimal, price: Decimal, tax: Decimal, desc, qi_id):
    sub = _money(qty * price)
    return {
        "line_no": line_no,
        "material_id": material.id,
        "description": desc,
        "uom": material.uom,
        "quantity": qty,
        "unit_price": price,
        "tax_percent": tax,
        "line_subtotal": sub,
        "line_tax": _money(sub * tax / 100),
        "quotation_item_id": qi_id,
    }


def _write_revision(
    db: Session,
    po: PurchaseOrder,
    revision: int,
    quotation_id: int,
    payload: dict,
    items: list[dict],
    actor: User,
    reason: str | None,
    amendment_id: int | None = None,
) -> PurchaseOrderRevision:
    rev = PurchaseOrderRevision(
        po_id=po.id,
        revision=revision,
        quotation_id=quotation_id,
        currency=payload["currency"],
        payment_terms=payload["payment_terms"],
        delivery_date=payload["delivery_date"],
        delivery_location=payload["delivery_location"],
        subtotal=payload["subtotal"],
        tax_total=payload["tax_total"],
        freight=payload["freight"],
        total=payload["total"],
        terms_hash=terms_hash(payload),
        reason=reason,
        amendment_id=amendment_id,
        created_by_id=actor.id,
    )
    db.add(rev)
    db.flush()
    for i in items:
        db.add(
            PurchaseOrderItem(
                revision_id=rev.id,
                po_id=po.id,
                line_no=i["line_no"],
                material_id=i["material_id"],
                description=i["description"],
                uom=i["uom"],
                quantity=i["quantity"],
                unit_price=i["unit_price"],
                tax_percent=i["tax_percent"],
                line_subtotal=i["line_subtotal"],
                line_tax=i["line_tax"],
                quotation_item_id=i["quotation_item_id"],
            )
        )
    db.flush()
    return rev


def _generate_pos(
    db: Session, p: PurchaseProposal, req: ProcurementRequirement, actor: User
) -> list[PurchaseOrder]:
    by_supplier: dict[int, list[PurchaseProposalLine]] = {}
    for ln in p.lines:
        by_supplier.setdefault(ln.supplier_id, []).append(ln)
    out = []
    for supplier_id, lines in sorted(by_supplier.items()):
        q = db.get(Quotation, lines[0].quotation_id)
        items = []
        for n, ln in enumerate(lines, start=1):
            qi = db.get(QuotationItem, ln.quotation_item_id)
            items.append(
                _item(
                    n,
                    req.material,
                    ln.quantity,
                    ln.unit_price,
                    ln.tax_percent,
                    qi.description or req.material.name,
                    qi.id,
                )
            )
        from app.services import quotations as qsvc

        days = qsvc.effective_delivery_days(q, db.get(QuotationItem, lines[0].quotation_item_id))
        delivery = q.delivery_date or (
            date.today() + timedelta(days=days) if days is not None else None
        )
        freight = sum(
            (
                db.get(Quotation, qid).freight or Decimal(0)
                for qid in {ln.quotation_id for ln in lines}
            ),
            Decimal(0),
        )
        payload = _rev_payload(
            supplier_id=supplier_id,
            currency=q.currency,
            payment_terms=q.payment_terms,
            delivery_date=delivery,
            delivery_location=q.rfq.delivery_location if q.rfq else None,
            freight=freight,
            items=items,
        )
        po = PurchaseOrder(
            proposal_id=p.id,
            requirement_id=req.id,
            supplier_id=supplier_id,
            status=PoStatus.ISSUED.value,
            current_revision=1,
            created_by_id=actor.id,
        )
        db.add(po)
        db.flush()
        _write_revision(db, po, 1, q.id, payload, items, actor, f"Approved via {p.number}")
        db.refresh(po)
        audit.record(
            db,
            actor=actor,
            action="po.issue",
            entity_type="purchase_order",
            entity_id=po.id,
            after={"number": po.number, "terms_hash": po.current.terms_hash, **payload},
        )
        out.append(po)
    return out


def get_po(db: Session, po_id: int, lock: bool = False) -> PurchaseOrder:
    stmt = select(PurchaseOrder).where(PurchaseOrder.id == po_id)
    if lock:
        stmt = stmt.with_for_update(of=PurchaseOrder).execution_options(populate_existing=True)
    po = db.execute(stmt).scalar_one_or_none()
    if po is None:
        raise NotFound("po_not_found", "Purchase order not found")
    return po


def revision_payload(po: PurchaseOrder, rev: PurchaseOrderRevision) -> dict:
    return _rev_payload(
        supplier_id=po.supplier_id,
        currency=rev.currency,
        payment_terms=rev.payment_terms,
        delivery_date=rev.delivery_date,
        delivery_location=rev.delivery_location,
        freight=rev.freight,
        items=[
            {
                "line_no": i.line_no,
                "material_id": i.material_id,
                "uom": i.uom,
                "quantity": i.quantity,
                "unit_price": i.unit_price,
                "tax_percent": i.tax_percent,
                "line_subtotal": i.line_subtotal,
                "line_tax": i.line_tax,
            }
            for i in rev.items
        ],
    )


def terms_intact(po: PurchaseOrder) -> bool:
    return all(terms_hash(revision_payload(po, r)) == r.terms_hash for r in po.revisions)


def po_message(po: PurchaseOrder) -> tuple[str, str]:
    rev = po.current
    lines = [
        f"Dear {po.supplier.legal_name},",
        "",
        f"Please find our purchase order {po.number}"
        + (f" (revision {rev.revision})" if rev.revision > 1 else "")
        + ".",
        "",
    ]
    for i in rev.items:
        lines.append(
            f"{i.line_no}. {i.material.code} {i.description or i.material.name}: "
            f"{i.quantity.normalize():f} {i.uom} × {rev.currency} {i.unit_price.normalize():f} "
            f"+ GST {i.tax_percent.normalize():f}%"
        )
    lines += [
        "",
        f"Subtotal: {rev.currency} {rev.subtotal:,.2f}",
        f"Tax: {rev.currency} {rev.tax_total:,.2f}",
        f"Freight: {rev.currency} {rev.freight:,.2f}",
        f"Total: {rev.currency} {rev.total:,.2f}",
        f"Payment terms: {rev.payment_terms or 'as agreed'}",
        f"Delivery by: {rev.delivery_date or 'as quoted'}",
        f"Deliver to: {rev.delivery_location or 'Apex Industrial Components'}",
        "",
        "These terms are confirmed and locked. Any change requires a written amendment issued by "
        "Apex. Please acknowledge this order quoting the PO number.",
        "",
        "Apex Industrial Components Pvt. Ltd. — Procurement",
    ]
    return f"Purchase Order {po.number} — Apex Industrial Components", "\n".join(lines)


def _po_contact(po: PurchaseOrder):
    contacts = [c for c in po.supplier.contacts if c.is_active]
    verified = [c for c in contacts if c.verification_status == ContactVerification.VERIFIED.value]
    pool = verified or contacts
    return next((c for c in pool if c.is_primary), pool[0] if pool else None)


RECEIVING = (PoStatus.PARTIALLY_RECEIVED.value, PoStatus.RECEIVED.value)
AMENDABLE = (PoStatus.ISSUED.value, PoStatus.SENT.value, PoStatus.PARTIALLY_RECEIVED.value)


def _sendable(po: PurchaseOrder) -> bool:
    """New PO, or amended terms not yet re-sent while deliveries are under way."""
    return po.status == PoStatus.ISSUED.value or (po.status in RECEIVING and po.send_status is None)


def send_po(db: Session, *, actor: User, po_id: int) -> PurchaseOrder:
    po = get_po(db, po_id, lock=True)
    if not _sendable(po):
        raise Conflict("invalid_status", f"{po.number} is {po.status}")
    contact = _po_contact(po)
    if contact is not None and contact.email:
        po.send_channel = Channel.EMAIL.value
        po.send_status = SendStatus.QUEUED.value
    else:
        po.send_channel = contact.preferred_channel if contact else Channel.PORTAL.value
        po.send_status = SendStatus.MANUAL.value
    audit.record(
        db,
        actor=actor,
        action="po.send",
        entity_type="purchase_order",
        entity_id=po.id,
        after={"channel": po.send_channel, "send_status": po.send_status},
    )
    db.commit()
    if po.send_status == SendStatus.QUEUED.value:
        from app.worker import dispatch_po

        dispatch_po.delay(po.id)
    db.refresh(po)
    return po


def dispatch_po(db: Session, po_id: int) -> None:
    """Background: email the PO (idempotent)."""
    po = get_po(db, po_id, lock=True)
    if po.send_status != SendStatus.QUEUED.value:
        return
    contact = _po_contact(po)
    subject, body = po_message(po)
    to = contact.email if contact else None
    try:
        if not to:
            raise messaging.SendError("No email address")
        provider_id = messaging.send_email(to, subject, body)
    except messaging.SendError as e:
        po.send_status = SendStatus.FAILED.value
        po.send_error = str(e)[:500]
        notify(
            db,
            users_with_permission(db, P.PO_MANAGE.value),
            kind="send_failed",
            title=f"{po.number}: sending to {po.supplier.code} failed",
            body=str(e)[:300],
            link=f"/purchase-orders/{po.id}",
        )
        db.commit()
        return
    _mark_po_sent(db, po, Channel.EMAIL.value, to, subject, body, None, provider_id)
    db.commit()


def _mark_po_sent(db, po, channel, to, subject, body, actor, provider_id=None, note=None):
    now = _now()
    if po.status == PoStatus.ISSUED.value:
        po.status = PoStatus.SENT.value
    po.send_status = SendStatus.SENT.value
    po.send_error = None
    po.sent_at = now
    db.add(
        SupplierCommunication(
            supplier_id=po.supplier_id,
            contact_id=(_po_contact(po).id if _po_contact(po) else None),
            direction=Direction.OUTBOUND.value,
            channel=channel,
            kind=CommKind.PURCHASE_ORDER.value,
            recipient=to,
            subject=subject,
            body=body if note is None else f"{note}\n\n{body}",
            occurred_at=now,
            identity_status=IdentityStatus.INTERNAL.value,
            recorded_by_id=actor.id if actor else None,
            extra={
                "po_id": po.id,
                "revision": po.current_revision,
                "provider_message_id": provider_id,
            },
        )
    )


def mark_po_sent(db: Session, *, actor: User, po_id: int, note: str | None) -> PurchaseOrder:
    note = _reason(note, "confirming a manual dispatch")
    po = get_po(db, po_id, lock=True)
    if not _sendable(po) and po.send_status not in (
        SendStatus.MANUAL.value,
        SendStatus.FAILED.value,
    ):
        raise Conflict("invalid_status", f"{po.number} is {po.status}")
    if po.status not in (PoStatus.ISSUED.value, *RECEIVING):
        raise Conflict("invalid_status", f"{po.number} is {po.status}")
    if po.send_status not in (SendStatus.MANUAL.value, SendStatus.FAILED.value, None):
        raise Conflict("invalid_status", f"{po.number} is being sent by email")
    subject, body = po_message(po)
    _mark_po_sent(
        db, po, po.send_channel or Channel.PORTAL.value, None, subject, body, actor, note=note
    )
    audit.record(
        db,
        actor=actor,
        action="po.mark_sent",
        entity_type="purchase_order",
        entity_id=po.id,
        reason=note,
    )
    db.commit()
    db.refresh(po)
    return po


def cancel_po(db: Session, *, actor: User, po_id: int, reason: str | None) -> PurchaseOrder:
    reason = _reason(reason, "cancelling a purchase order")
    po = get_po(db, po_id)
    req = _lock_requirement(db, po.requirement_id)
    po = get_po(db, po_id, lock=True)
    if po.status not in (PoStatus.ISSUED.value, PoStatus.SENT.value):
        raise Conflict(
            "invalid_status",
            f"{po.number} is {po.status}; once goods are received, close it short instead",
        )
    from app.models import GoodsReceipt, ReceiptStatus

    if db.scalar(
        select(GoodsReceipt.id).where(
            GoodsReceipt.po_id == po.id, GoodsReceipt.status != ReceiptStatus.CANCELLED.value
        )
    ):
        raise Conflict("goods_received", f"{po.number} has receipts; close it short instead")
    po.status = PoStatus.CANCELLED.value
    po.cancelled_by_id = actor.id
    po.cancelled_at = _now()
    po.cancel_reason = reason
    for a in db.scalars(
        select(PurchaseOrderAmendment).where(
            PurchaseOrderAmendment.po_id == po.id,
            PurchaseOrderAmendment.status == AmendmentStatus.PENDING_APPROVAL.value,
        )
    ):
        a.status = AmendmentStatus.WITHDRAWN.value
        a.decided_at = _now()
    audit.record(
        db,
        actor=actor,
        action="po.cancel",
        entity_type="purchase_order",
        entity_id=po.id,
        after={"status": po.status},
        reason=reason,
    )
    remaining = db.scalars(
        select(PurchaseOrder).where(
            PurchaseOrder.requirement_id == req.id,
            PurchaseOrder.status != PoStatus.CANCELLED.value,
            PurchaseOrder.id != po.id,
        )
    ).all()
    outcome = "Other POs for this requirement remain active."
    if not remaining and req.status == RequirementStatus.ORDERED.value:
        newer = procurement.active_requirement(db, req.material_id)
        if newer is None:
            req.status = RequirementStatus.FINALISED.value
            procurement.snapshot(db, req, "PO_CANCELLED", actor, f"{po.number} cancelled: {reason}")
            outcome = f"{req.number} is back to FINALISED for a new allocation."
        else:
            outcome = (
                f"{req.number} stays ORDERED because {newer.number} is already open for this "
                f"material — reopen/adjust {newer.number} to cover the cancelled quantity."
            )
    notify(
        db,
        users_with_permission(db, P.PROCUREMENT_MANAGE.value),
        kind="po_cancelled",
        title=f"{po.number} ({po.supplier.code}) cancelled",
        body=f"{reason}. {outcome}",
        link=f"/purchase-orders/{po.id}",
        exclude=actor.id,
    )
    db.commit()
    db.refresh(po)
    return po


# ---------------------------------------------------------------- amendments
def request_amendment(
    db: Session,
    *,
    actor: User,
    po_id: int,
    reason: str | None,
    supplier_agreement_ref: str | None,
    payment_terms: str | None = None,
    delivery_date: date | None = None,
    freight: Decimal | None = None,
    items: list[dict] | None = None,
) -> PurchaseOrderAmendment:
    reason = _reason(reason, "a PO amendment")
    ref = _reason(supplier_agreement_ref, "a PO amendment (supplier agreement reference)")
    po = get_po(db, po_id, lock=True)
    if po.status not in AMENDABLE:
        raise Conflict("invalid_status", f"{po.number} is {po.status}")
    if db.scalars(
        select(PurchaseOrderAmendment).where(
            PurchaseOrderAmendment.po_id == po.id,
            PurchaseOrderAmendment.status == AmendmentStatus.PENDING_APPROVAL.value,
        )
    ).first():
        raise Conflict("amendment_pending", f"{po.number} already has a pending amendment")
    cur = po.current
    by_line = {i.line_no: i for i in cur.items}
    from app.services import receiving

    received = {ln: r["received"] for ln, r in receiving.po_lines(db, po).items()}
    new_items = []
    changes = {i["line_no"]: i for i in (items or [])}
    unknown = set(changes) - set(by_line)
    if unknown:
        raise DomainError("invalid_line", f"Unknown PO line(s): {sorted(unknown)}")
    for ln, it in sorted(by_line.items()):
        ch = changes.get(ln, {})
        qty = to_qty(ch["quantity"]) if ch.get("quantity") is not None else it.quantity
        price = (
            Decimal(str(ch["unit_price"])) if ch.get("unit_price") is not None else it.unit_price
        )
        tax = (
            Decimal(str(ch["tax_percent"])) if ch.get("tax_percent") is not None else it.tax_percent
        )
        if qty <= 0 or price < 0 or tax < 0:
            raise DomainError("invalid_values", f"Line {ln}: invalid quantity/price/tax")
        if qty < received.get(ln, Decimal(0)):
            raise DomainError(
                "below_received",
                f"Line {ln}: {received[ln].normalize():f} already received; quantity cannot be "
                "lower",
            )
        new_items.append(
            _item(ln, it.material, qty, price, tax, it.description, it.quotation_item_id)
        )
    payload = _rev_payload(
        supplier_id=po.supplier_id,
        currency=cur.currency,
        payment_terms=payment_terms if payment_terms is not None else cur.payment_terms,
        delivery_date=delivery_date if delivery_date is not None else cur.delivery_date,
        delivery_location=cur.delivery_location,
        freight=Decimal(str(freight)) if freight is not None else cur.freight,
        items=new_items,
    )
    if terms_hash(payload) == cur.terms_hash:
        raise DomainError("no_change", "The amendment does not change any term")
    a = PurchaseOrderAmendment(
        po_id=po.id,
        base_revision=cur.revision,
        proposed=audit._jsonable({**payload, "items_full": new_items}),
        old_total=cur.total,
        new_total=payload["total"],
        reason=reason,
        supplier_agreement_ref=ref,
        required_level=required_level(db, payload["total"]),
        status=AmendmentStatus.PENDING_APPROVAL.value,
        requested_by_id=actor.id,
    )
    db.add(a)
    db.flush()
    audit.record(
        db,
        actor=actor,
        action="po.amendment_request",
        entity_type="purchase_order",
        entity_id=po.id,
        before=revision_payload(po, cur),
        after=payload,
        reason=f"{reason} (supplier agreement: {ref})",
    )
    notify(
        db,
        approvers_for(db, a.required_level),
        kind="approval_requested",
        title=f"Amendment approval needed: {po.number} rev {cur.revision + 1}",
        body=f"Total ₹{cur.total:,.2f} → ₹{a.new_total:,.2f}. {reason}",
        link=f"/purchase-orders/{po.id}",
        exclude=actor.id,
    )
    db.commit()
    db.refresh(a)
    return a


def decide_amendment(
    db: Session, *, actor: User, amendment_id: int, approve: bool, note: str | None
) -> PurchaseOrderAmendment:
    a = db.execute(
        select(PurchaseOrderAmendment)
        .where(PurchaseOrderAmendment.id == amendment_id)
        .with_for_update(of=PurchaseOrderAmendment)
    ).scalar_one_or_none()
    if a is None:
        raise NotFound("amendment_not_found", "Amendment not found")
    if a.status != AmendmentStatus.PENDING_APPROVAL.value:
        raise Conflict("invalid_status", f"Amendment is {a.status}")
    po = get_po(db, a.po_id, lock=True)
    lvl = _check_approver(actor, a.requested_by_id, a.required_level)
    note = (note or "").strip() or None
    if not approve and not note:
        raise DomainError("reason_required", "A reason is required to reject")
    if approve and po.current_revision != a.base_revision:
        raise Conflict("stale_amendment", "The PO changed since this amendment was requested")
    if approve and po.status not in AMENDABLE:
        raise Conflict("invalid_status", f"{po.number} is {po.status}")
    db.add(
        PurchaseApproval(
            amendment_id=a.id,
            approver_id=actor.id,
            approver_level=lvl,
            required_level=a.required_level,
            value=a.new_total,
            decision=ApprovalDecision.APPROVED.value
            if approve
            else ApprovalDecision.REJECTED.value,
            note=note,
        )
    )
    a.status = AmendmentStatus.APPROVED.value if approve else AmendmentStatus.REJECTED.value
    a.decided_at = _now()
    if approve:
        prop = a.proposed
        items = []
        for i in prop["items_full"]:
            items.append(
                {
                    **i,
                    "quantity": Decimal(i["quantity"]),
                    "unit_price": Decimal(i["unit_price"]),
                    "tax_percent": Decimal(i["tax_percent"]),
                    "line_subtotal": Decimal(i["line_subtotal"]),
                    "line_tax": Decimal(i["line_tax"]),
                }
            )
        payload = _rev_payload(
            supplier_id=po.supplier_id,
            currency=prop["currency"],
            payment_terms=prop["payment_terms"],
            delivery_date=date.fromisoformat(prop["delivery_date"])
            if prop["delivery_date"]
            else None,
            delivery_location=prop["delivery_location"],
            freight=Decimal(prop["freight"]),
            items=items,
        )
        _write_revision(
            db,
            po,
            a.base_revision + 1,
            po.current.quotation_id,
            payload,
            items,
            actor,
            f"Amendment: {a.reason} (supplier agreement: {a.supplier_agreement_ref})",
            amendment_id=a.id,
        )
        po.current_revision = a.base_revision + 1
        if po.status == PoStatus.SENT.value:
            po.status = PoStatus.ISSUED.value  # amended terms must be communicated again
        po.send_status = None
        db.flush()
        db.refresh(po)
        from app.services import receiving

        receiving.refresh_po_status(db, po, actor)
    audit.record(
        db,
        actor=actor,
        action="po.amendment_approve" if approve else "po.amendment_reject",
        entity_type="purchase_order",
        entity_id=po.id,
        after={"amendment_id": a.id, "status": a.status, "revision": po.current_revision},
        reason=note,
    )
    notify(
        db,
        [a.requested_by_id],
        kind="amendment_decided",
        title=f"{po.number} amendment {a.status.lower()}",
        body=note,
        link=f"/purchase-orders/{po.id}",
    )
    db.commit()
    db.refresh(a)
    return a


def pending_for(db: Session, user: User) -> dict:
    """What this user can approve right now."""
    lvl = user_level(user)
    if lvl == 0:
        return {"proposals": [], "amendments": []}
    props = db.scalars(
        select(PurchaseProposal)
        .where(
            PurchaseProposal.status == ProposalStatus.PENDING_APPROVAL.value,
            PurchaseProposal.required_level <= lvl,
            PurchaseProposal.submitted_by_id != user.id,
        )
        .order_by(PurchaseProposal.id)
    ).all()
    amends = db.scalars(
        select(PurchaseOrderAmendment)
        .where(
            PurchaseOrderAmendment.status == AmendmentStatus.PENDING_APPROVAL.value,
            PurchaseOrderAmendment.required_level <= lvl,
            PurchaseOrderAmendment.requested_by_id != user.id,
        )
        .order_by(PurchaseOrderAmendment.id)
    ).all()
    return {"proposals": list(props), "amendments": list(amends)}
