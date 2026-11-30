"""RFQs and centralised supplier communication (FR-07).

Identity rule: a reply is attributed to a supplier automatically only when the sender address /
number matches a VERIFIED supplier contact. Anything else (unknown sender, unverified contact,
a number shared by several suppliers) goes to a human verification queue — a company name in the
message text is never enough.
"""

import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.errors import Conflict, DomainError, Forbidden, NotFound
from app.core.rbac import P
from app.models import (
    NEEDS_VERIFICATION,
    Channel,
    CommKind,
    CommunicationAttachment,
    ContactVerification,
    Direction,
    IdentityStatus,
    MaterialRequisition,
    ProcurementRequirement,
    RequirementStatus,
    ResponseStatus,
    Rfq,
    RfqRecipient,
    RfqStatus,
    SendStatus,
    Supplier,
    SupplierCommunication,
    SupplierContact,
    SupplierStatus,
    User,
)
from app.services import audit, messaging, storage
from app.services import settings as settings_svc
from app.services.ledger import to_qty
from app.services.notify import notify, users_with_permission
from app.services.suppliers import normalize_email, normalize_phone

OPEN_RFQ = (RfqStatus.DRAFT.value, RfqStatus.SENT.value)
RFQ_NUMBER_RE = re.compile(r"\bRFQ-\d{6}\b", re.IGNORECASE)
TRUSTED = (IdentityStatus.MATCHED.value, IdentityStatus.HUMAN_VERIFIED.value)


def _now() -> datetime:
    return datetime.now(UTC)


def _link(rfq: Rfq) -> str:
    return f"/rfqs/{rfq.id}"


def _reason(reason: str | None, what: str = "this operation") -> str:
    if not reason or not reason.strip():
        raise DomainError("reason_required", f"A reason is required for {what}")
    return reason.strip()


def open_rfqs(db: Session, requirement_id: int) -> list[Rfq]:
    return list(
        db.scalars(
            select(Rfq).where(Rfq.requirement_id == requirement_id, Rfq.status.in_(OPEN_RFQ))
        )
    )


def get(db: Session, rfq_id: int, lock: bool = False) -> Rfq:
    stmt = select(Rfq).where(Rfq.id == rfq_id)
    if lock:
        stmt = stmt.with_for_update(of=Rfq).execution_options(populate_existing=True)
    rfq = db.execute(stmt).scalar_one_or_none()
    if rfq is None:
        raise NotFound("rfq_not_found", "RFQ not found")
    return rfq


# ---------------------------------------------------------------- authoring
def _resolve_recipient(db: Session, supplier_id: int, contact_id: int | None, channel: str | None):
    s = db.get(Supplier, supplier_id)
    if s is None:
        raise NotFound("supplier_not_found", f"Supplier {supplier_id} not found")
    if s.status != SupplierStatus.ACTIVE.value:
        raise DomainError("supplier_not_active", f"{s.code} is {s.status}")
    contact = None
    if contact_id is not None:
        contact = db.get(SupplierContact, contact_id)
        if contact is None or contact.supplier_id != s.id or not contact.is_active:
            raise DomainError("invalid_contact", f"Contact does not belong to {s.code}")
    else:
        active = [c for c in s.contacts if c.is_active]
        contact = next((c for c in active if c.is_primary), active[0] if active else None)
    ch = (
        Channel(channel).value
        if channel
        else (contact.preferred_channel if contact else Channel.PORTAL.value)
    )
    if ch == Channel.EMAIL.value and not (contact and contact.email):
        raise DomainError("channel_details_missing", f"{s.code}: no email address for this contact")
    if ch == Channel.WHATSAPP.value and not (contact and contact.whatsapp):
        raise DomainError(
            "channel_details_missing", f"{s.code}: no WhatsApp number for this contact"
        )
    if ch == Channel.PHONE.value and not (contact and contact.phone):
        raise DomainError("channel_details_missing", f"{s.code}: no phone number for this contact")
    return s, contact, ch


def _demand_summary(db: Session, req: ProcurementRequirement) -> tuple[str, str | None, object]:
    reqs = [
        db.get(MaterialRequisition, ln.requisition_id)
        for ln in req.lines
        if ln.is_active and ln.shortage.quantity_short > 0
    ]
    by_facility: dict[str, Decimal] = {}
    for r in reqs:
        key = f"{r.facility.name} ({r.facility.code})"
        by_facility[key] = by_facility.get(key, Decimal(0)) + r.shortage.quantity_short
    location = "; ".join(f"{k}: {v.normalize():f}" for k, v in by_facility.items()) or None
    specs = req.material.specifications or {}
    spec_lines = [f"{k}: {v}" for k, v in specs.items()]
    spec_lines += sorted({r.specification for r in reqs if r.specification})
    required_by = min((r.required_by for r in reqs), default=None)
    return "\n".join(spec_lines), location, required_by


def create(
    db: Session,
    *,
    actor: User,
    requirement_id: int,
    recipients: list[dict],
    quantity: Decimal | None = None,
    response_due_at: datetime | None = None,
    notes: str | None = None,
    specification: str | None = None,
    delivery_location: str | None = None,
    revision_of_id: int | None = None,
) -> Rfq:
    from app.services import availability

    req = db.get(ProcurementRequirement, requirement_id)
    if req is None:
        raise NotFound("requirement_not_found", "Procurement requirement not found")
    availability.lock_materials(db, [req.material_id])
    db.refresh(req)
    if req.status not in (
        RequirementStatus.FINALISED.value,
        RequirementStatus.RFQ_IN_PROGRESS.value,
    ):
        raise Conflict(
            "requirement_not_finalised",
            f"{req.number} is {req.status}; RFQs are raised for finalised requirements",
        )
    existing = open_rfqs(db, req.id)
    if revision_of_id is None and existing:
        raise Conflict(
            "rfq_already_open",
            f"{existing[0].number} is already open for {req.number}; issue a revision instead",
            {"rfq_id": existing[0].id},
        )
    if revision_of_id is not None:
        prev = get(db, revision_of_id)
        if prev.requirement_id != req.id or prev.status != RfqStatus.SENT.value:
            raise DomainError(
                "invalid_revision", "Only a sent RFQ of this requirement can be revised"
            )
        if db.scalar(select(Rfq.id).where(Rfq.revision_of_id == prev.id)):
            raise Conflict("already_revised", f"{prev.number} already has a revision")
        if any(r.status == RfqStatus.DRAFT.value for r in existing):
            raise Conflict("draft_exists", "Finish or cancel the draft RFQ first")
    qty = to_qty(quantity) if quantity is not None else req.procurement_quantity
    if qty <= 0:
        raise DomainError("invalid_quantity", "RFQ quantity must be positive")
    if not recipients:
        raise DomainError("no_recipients", "Select at least one supplier")
    spec, location, required_by = _demand_summary(db, req)
    due = response_due_at or (
        _now() + timedelta(hours=int(settings_svc.get(db, "rfq.default_response_hours")))
    )
    if due <= _now():
        raise DomainError("invalid_deadline", "Response deadline must be in the future")
    rfq = Rfq(
        requirement_id=req.id,
        requirement_version=req.version,
        revision_of_id=revision_of_id,
        material_id=req.material_id,
        quantity=qty,
        specification=specification if specification is not None else spec,
        delivery_location=delivery_location if delivery_location is not None else location,
        required_by=required_by,
        response_due_at=due,
        notes=notes,
        status=RfqStatus.DRAFT.value,
        created_by_id=actor.id,
    )
    db.add(rfq)
    db.flush()
    seen = set()
    for rcp in recipients:
        sid = rcp["supplier_id"]
        if sid in seen:
            raise DomainError("duplicate_recipient", "A supplier can be added only once")
        seen.add(sid)
        s, contact, ch = _resolve_recipient(db, sid, rcp.get("contact_id"), rcp.get("channel"))
        db.add(
            RfqRecipient(
                rfq_id=rfq.id,
                supplier_id=s.id,
                contact_id=contact.id if contact else None,
                channel=ch,
                send_status=SendStatus.PENDING.value,
                response_status=ResponseStatus.AWAITING.value,
            )
        )
    db.flush()
    db.refresh(rfq)
    audit.record(
        db,
        actor=actor,
        action="rfq.create",
        entity_type="rfq",
        entity_id=rfq.id,
        after={
            "number": rfq.number,
            "requirement": req.number,
            "requirement_version": req.version,
            "quantity": qty,
            "revision_of_id": revision_of_id,
            "recipients": [r.supplier.code for r in rfq.recipients],
        },
    )
    db.commit()
    return rfq


def message(rfq: Rfq, recipient: RfqRecipient, kind: str = CommKind.RFQ.value) -> tuple[str, str]:
    """Deterministic RFQ text (AI-drafted follow-ups come in Phase 3)."""
    m = rfq.material
    name = recipient.contact.name if recipient.contact else recipient.supplier.legal_name
    prefix = "Reminder: " if kind == CommKind.REMINDER.value else ""
    subject = f"{prefix}Request for Quotation {rfq.number} — {m.name}"
    revision = ""
    if rfq.revision_of_id:
        revision = "This is a REVISED RFQ and replaces our earlier request for this item.\n\n"
    lines = [
        f"Dear {name},",
        "",
        (
            "This is a reminder that we have not yet received your quotation for the request below."
            if kind == CommKind.REMINDER.value
            else "Apex Industrial Components invites your quotation for the following item."
        ),
        "",
        revision.rstrip(),
        f"RFQ number:      {rfq.number}",
        f"Material:        {m.name} ({m.code})",
        f"Quantity:        {rfq.quantity.normalize():f} {m.uom}",
    ]
    if rfq.specification:
        lines += ["Specification:"] + [f"  {ln}" for ln in rfq.specification.splitlines()]
    if rfq.delivery_location:
        lines.append(f"Delivery to:     {rfq.delivery_location}")
    if rfq.required_by:
        lines.append(f"Required by:     {rfq.required_by:%d %b %Y}")
    lines += [
        f"Quote by:        {rfq.response_due_at:%d %b %Y %H:%M} UTC",
        "",
        "Please include unit price, taxes, freight, delivery lead time, payment terms, quote "
        "validity and any deviation from the specification. Quote the RFQ number in your reply.",
    ]
    if rfq.notes:
        lines += ["", rfq.notes]
    lines += ["", "Regards,", "Procurement, Apex Industrial Components"]
    return subject, "\n".join(ln for ln in lines if ln is not None)


def _destination(r: RfqRecipient) -> str | None:
    c = r.contact
    if c is None:
        return None
    return {
        Channel.EMAIL.value: c.email,
        Channel.WHATSAPP.value: c.whatsapp,
        Channel.PHONE.value: c.phone,
    }.get(r.channel)


def send(db: Session, *, actor: User, rfq_id: int) -> Rfq:
    rfq = get(db, rfq_id, lock=True)
    if rfq.status != RfqStatus.DRAFT.value:
        raise Conflict("invalid_status", f"{rfq.number} is {rfq.status}")
    if not rfq.recipients:
        raise DomainError("no_recipients", "Add at least one supplier")
    req = rfq.requirement
    if req.status not in (
        RequirementStatus.FINALISED.value,
        RequirementStatus.RFQ_IN_PROGRESS.value,
    ):
        raise Conflict(
            "requirement_not_finalised",
            f"{req.number} is {req.status}; finalise it before sending RFQs",
        )
    if rfq.response_due_at <= _now():
        raise DomainError("invalid_deadline", "Response deadline has passed; edit the RFQ first")
    rfq.status = RfqStatus.SENT.value
    rfq.sent_at = _now()
    queued = []
    for r in rfq.recipients:
        r.follow_up_due_at = rfq.response_due_at
        if r.channel == Channel.EMAIL.value:
            r.send_status = SendStatus.QUEUED.value
            queued.append(r.id)
        else:
            r.send_status = SendStatus.MANUAL.value
    if rfq.revision_of_id:
        prev = get(db, rfq.revision_of_id, lock=True)
        prev.status = RfqStatus.SUPERSEDED.value
        prev.closed_at = _now()
    if req.status == RequirementStatus.FINALISED.value:
        req.status = RequirementStatus.RFQ_IN_PROGRESS.value
    audit.record(
        db,
        actor=actor,
        action="rfq.send",
        entity_type="rfq",
        entity_id=rfq.id,
        after={
            "number": rfq.number,
            "recipients": [
                {"supplier": r.supplier.code, "channel": r.channel, "send_status": r.send_status}
                for r in rfq.recipients
            ],
        },
    )
    db.commit()
    _enqueue(queued, CommKind.RFQ.value)
    db.refresh(rfq)
    return rfq


def _enqueue(recipient_ids: list[int], kind: str) -> None:
    from app.worker import dispatch_rfq_message

    for rid in recipient_ids:
        dispatch_rfq_message.delay(rid, kind)


def dispatch(db: Session, recipient_id: int, kind: str) -> None:
    """Background: deliver one RFQ/reminder email and record it in the communication log.
    Idempotent for the initial RFQ (a re-delivered task does not email twice)."""
    r = db.execute(
        select(RfqRecipient).where(RfqRecipient.id == recipient_id).with_for_update(of=RfqRecipient)
    ).scalar_one_or_none()
    if r is None:
        return
    if kind == CommKind.RFQ.value and r.send_status == SendStatus.SENT.value:
        return
    to = _destination(r)
    subject, body = message(r.rfq, r, kind)
    try:
        if not to:
            raise messaging.SendError("No destination address")
        provider_id = messaging.send_email(to, subject, body)
    except messaging.SendError as e:
        if kind == CommKind.RFQ.value:
            r.send_status = SendStatus.FAILED.value
        r.send_error = str(e)[:500]
        notify(
            db,
            [r.rfq.created_by_id],
            kind="send_failed",
            title=f"{r.rfq.number}: sending to {r.supplier.code} failed",
            body=str(e)[:300],
            link=_link(r.rfq),
        )
        db.commit()
        return
    now = _now()
    if kind == CommKind.RFQ.value:
        r.send_status = SendStatus.SENT.value
        r.sent_at = now
        r.send_error = None
    db.add(
        SupplierCommunication(
            supplier_id=r.supplier_id,
            contact_id=r.contact_id,
            rfq_id=r.rfq_id,
            direction=Direction.OUTBOUND.value,
            channel=Channel.EMAIL.value,
            kind=kind,
            recipient=to,
            subject=subject,
            body=body,
            occurred_at=now,
            identity_status=IdentityStatus.INTERNAL.value,
            extra={"provider_message_id": provider_id},
        )
    )
    db.commit()


def mark_sent(db: Session, *, actor: User, rfq_id: int, recipient_id: int, note: str | None):
    """Manual channels (WhatsApp/phone/portal): the employee confirms the RFQ went out."""
    rfq = get(db, rfq_id, lock=True)
    r = next((x for x in rfq.recipients if x.id == recipient_id), None)
    if r is None:
        raise NotFound("recipient_not_found", "Recipient not found on this RFQ")
    if rfq.status != RfqStatus.SENT.value:
        raise Conflict("invalid_status", f"{rfq.number} is {rfq.status}")
    if r.send_status not in (SendStatus.MANUAL.value, SendStatus.FAILED.value):
        raise Conflict("invalid_status", f"Recipient is {r.send_status}")
    subject, body = message(rfq, r)
    r.send_status = SendStatus.SENT.value
    r.sent_at = _now()
    db.add(
        SupplierCommunication(
            supplier_id=r.supplier_id,
            contact_id=r.contact_id,
            rfq_id=rfq.id,
            direction=Direction.OUTBOUND.value,
            channel=r.channel,
            kind=CommKind.RFQ.value,
            recipient=_destination(r),
            subject=subject,
            body=body + (f"\n\n[Sent manually: {note}]" if note else ""),
            occurred_at=r.sent_at,
            identity_status=IdentityStatus.INTERNAL.value,
            recorded_by_id=actor.id,
        )
    )
    audit.record(
        db,
        actor=actor,
        action="rfq.mark_sent",
        entity_type="rfq",
        entity_id=rfq.id,
        after={"supplier": r.supplier.code, "channel": r.channel},
        reason=note,
    )
    db.commit()
    return rfq


def close(db: Session, *, actor: User, rfq_id: int, reason: str | None = None) -> Rfq:
    rfq = get(db, rfq_id, lock=True)
    if rfq.status != RfqStatus.SENT.value:
        raise Conflict("invalid_status", f"{rfq.number} is {rfq.status}")
    rfq.status = RfqStatus.CLOSED.value
    rfq.closed_at = _now()
    for r in rfq.recipients:
        if r.response_status == ResponseStatus.AWAITING.value:
            r.response_status = ResponseStatus.NO_RESPONSE.value
    audit.record(
        db,
        actor=actor,
        action="rfq.close",
        entity_type="rfq",
        entity_id=rfq.id,
        after={"status": rfq.status},
        reason=reason,
    )
    db.commit()
    return rfq


def cancel(db: Session, *, actor: User, rfq_id: int, reason: str | None) -> Rfq:
    reason = _reason(reason, "cancelling an RFQ")
    rfq = get(db, rfq_id, lock=True)
    if rfq.status not in OPEN_RFQ:
        raise Conflict("invalid_status", f"{rfq.number} is {rfq.status}")
    _cancel(db, rfq, actor, reason)
    req = rfq.requirement
    if req.status == RequirementStatus.RFQ_IN_PROGRESS.value and not [
        x for x in open_rfqs(db, req.id) if x.id != rfq.id
    ]:
        req.status = RequirementStatus.FINALISED.value
    db.commit()
    return rfq


def _cancel(db: Session, rfq: Rfq, actor: User, reason: str) -> None:
    rfq.status = RfqStatus.CANCELLED.value
    rfq.closed_at = _now()
    audit.record(
        db,
        actor=actor,
        action="rfq.cancel",
        entity_type="rfq",
        entity_id=rfq.id,
        after={"status": rfq.status},
        reason=reason,
    )


def cancel_open_for_requirement(db: Session, requirement_id: int, actor: User, reason: str):
    for rfq in open_rfqs(db, requirement_id):
        _cancel(db, rfq, actor, reason)


# ---------------------------------------------------------------- inbound / responses
def _store_attachments(db: Session, comm: SupplierCommunication, files, actor: User | None):
    for filename, content_type, data in files or []:
        digest, key = storage.store(data, content_type or "application/octet-stream")
        db.add(
            CommunicationAttachment(
                communication_id=comm.id,
                filename=(filename or "attachment")[:255],
                content_type=(content_type or "application/octet-stream")[:120],
                size_bytes=len(data),
                sha256=digest,
                storage_key=key,
                uploaded_by_id=actor.id if actor else None,
            )
        )


def _match_sender(db: Session, channel: str, sender: str) -> tuple[str, list[SupplierContact]]:
    if channel == Channel.EMAIL.value:
        addr = normalize_email(sender)
        contacts = db.scalars(
            select(SupplierContact).where(
                func.lower(SupplierContact.email) == addr, SupplierContact.is_active
            )
        ).all()
        return addr, list(contacts)
    number = normalize_phone(sender)
    contacts = db.scalars(
        select(SupplierContact).where(
            or_(SupplierContact.whatsapp == number, SupplierContact.phone == number),
            SupplierContact.is_active,
        )
    ).all()
    return number, list(contacts)


def _guess_rfq(db: Session, supplier_id: int | None, text: str) -> int | None:
    m = RFQ_NUMBER_RE.search(text or "")
    if m:
        rfq_id = db.scalar(select(Rfq.id).where(Rfq.number == m.group(0).upper()))
        if rfq_id:
            return rfq_id
    if supplier_id is None:
        return None
    awaiting = db.scalars(
        select(RfqRecipient.rfq_id)
        .join(Rfq, Rfq.id == RfqRecipient.rfq_id)
        .where(
            RfqRecipient.supplier_id == supplier_id,
            Rfq.status == RfqStatus.SENT.value,
            RfqRecipient.response_status == ResponseStatus.AWAITING.value,
        )
    ).all()
    return awaiting[0] if len(awaiting) == 1 else None


def _apply_to_rfq(db: Session, comm: SupplierCommunication) -> None:
    """A trusted reply linked to an RFQ updates that supplier's response status."""
    if comm.rfq_id is None or comm.supplier_id is None or comm.identity_status not in TRUSTED:
        return
    r = db.execute(
        select(RfqRecipient).where(
            RfqRecipient.rfq_id == comm.rfq_id, RfqRecipient.supplier_id == comm.supplier_id
        )
    ).scalar_one_or_none()
    if r is None:
        comm.identity_note = (
            comm.identity_note or ""
        ) + " [supplier is not a recipient of this RFQ]"
        return
    if comm.kind == CommKind.RESPONSE.value:
        declined = bool((comm.extra or {}).get("declined"))
        r.response_status = (
            ResponseStatus.DECLINED.value if declined else ResponseStatus.RESPONDED.value
        )
        r.responded_at = comm.occurred_at
    notify(
        db,
        [r.rfq.created_by_id],
        kind="rfq_response",
        title=f"{r.rfq.number}: {comm.kind.lower()} from {r.supplier.code}",
        body=(comm.body or "")[:200],
        link=_link(r.rfq),
    )


def inbound(
    db: Session,
    *,
    channel: Channel,
    sender: str,
    body: str | None,
    subject: str | None = None,
    external_message_id: str | None = None,
    occurred_at: datetime | None = None,
    attachments=None,
) -> SupplierCommunication:
    """Webhook from an email/WhatsApp provider. Idempotent on the provider message id."""
    channel = Channel(channel).value
    if channel not in (Channel.EMAIL.value, Channel.WHATSAPP.value):
        raise DomainError("unsupported_channel", "Inbound webhooks support EMAIL and WHATSAPP")
    if external_message_id:
        existing = db.scalar(
            select(SupplierCommunication).where(
                SupplierCommunication.external_message_id == external_message_id
            )
        )
        if existing:
            return existing
    try:
        normalized, contacts = _match_sender(db, channel, sender)
    except DomainError:
        normalized, contacts = sender, []
    suppliers = {c.supplier_id for c in contacts}
    supplier_id = contact_id = None
    extra: dict = {}
    if len(suppliers) == 1:
        verified = [
            c for c in contacts if c.verification_status == ContactVerification.VERIFIED.value
        ]
        if verified:
            status, supplier_id, contact_id = (
                IdentityStatus.MATCHED.value,
                verified[0].supplier_id,
                verified[0].id,
            )
            note = f"Matched verified contact {verified[0].name}"
        else:
            status = IdentityStatus.UNVERIFIED_CONTACT.value
            extra["candidate_supplier_id"] = contacts[0].supplier_id
            extra["candidate_contact_id"] = contacts[0].id
            note = "Sender matches a supplier contact that is not verified yet"
    elif len(suppliers) > 1:
        status = IdentityStatus.UNKNOWN.value
        extra["candidate_supplier_ids"] = sorted(suppliers)
        note = "Sender matches contacts of several suppliers"
    else:
        status = IdentityStatus.UNKNOWN.value
        note = "Sender does not match any supplier contact"
    comm = SupplierCommunication(
        supplier_id=supplier_id,
        contact_id=contact_id,
        direction=Direction.INBOUND.value,
        channel=channel,
        kind=CommKind.RESPONSE.value,
        sender=normalized,
        subject=subject,
        body=body,
        occurred_at=occurred_at or _now(),
        identity_status=status,
        identity_note=note,
        external_message_id=external_message_id,
        extra=extra,
    )
    comm.rfq_id = _guess_rfq(db, supplier_id, f"{subject or ''}\n{body or ''}")
    db.add(comm)
    db.flush()
    _store_attachments(db, comm, attachments, None)
    if status in TRUSTED:
        _apply_to_rfq(db, comm)
    else:
        notify(
            db,
            users_with_permission(db, P.SUPPLIERS_VERIFY.value),
            kind="verify_sender",
            title=f"Unverified {channel.lower()} message from {normalized}",
            body=note,
            link="/inbox",
        )
    audit.record(
        db,
        actor=None,
        action="communication.inbound",
        entity_type="supplier_communication",
        entity_id=comm.id,
        after={
            "channel": channel,
            "sender": normalized,
            "identity_status": status,
            "rfq_id": comm.rfq_id,
            "attachments": len(attachments or []),
        },
    )
    db.commit()
    return comm


def record_manual(
    db: Session,
    *,
    actor: User,
    supplier_id: int,
    channel: Channel,
    kind: CommKind,
    body: str,
    rfq_id: int | None = None,
    contact_id: int | None = None,
    subject: str | None = None,
    occurred_at: datetime | None = None,
    declined: bool = False,
    verification_note: str | None = None,
    attachments=None,
) -> SupplierCommunication:
    """Employee records a phone-call outcome / portal response / forwarded document (FR-07).
    Attribution is trusted only if the chosen contact is verified, or the recorder holds the
    verification permission and states how identity was confirmed; otherwise it is queued."""
    s = db.get(Supplier, supplier_id)
    if s is None:
        raise NotFound("supplier_not_found", "Supplier not found")
    contact = None
    if contact_id is not None:
        contact = db.get(SupplierContact, contact_id)
        if contact is None or contact.supplier_id != s.id:
            raise DomainError("invalid_contact", "Contact does not belong to this supplier")
    if rfq_id is not None:
        get(db, rfq_id)
    if not (body or "").strip() and not attachments:
        raise DomainError("empty_message", "Enter the response text or attach a document")
    if contact and contact.verification_status == ContactVerification.VERIFIED.value:
        status, note = (
            IdentityStatus.MATCHED.value,
            f"Recorded against verified contact {contact.name}",
        )
    elif P.SUPPLIERS_VERIFY.value in actor.permission_codes and (verification_note or "").strip():
        status, note = IdentityStatus.HUMAN_VERIFIED.value, verification_note.strip()
    else:
        status, note = (
            IdentityStatus.UNVERIFIED_CONTACT.value,
            ("Recorded by employee; contact not verified — needs verification"),
        )
    trusted = status in TRUSTED
    comm = SupplierCommunication(
        supplier_id=s.id if trusted else None,
        contact_id=contact.id if contact and trusted else None,
        rfq_id=rfq_id,
        direction=Direction.INBOUND.value,
        channel=Channel(channel).value,
        kind=CommKind(kind).value,
        sender=(contact.email or contact.phone or contact.name) if contact else s.legal_name,
        subject=subject,
        body=body,
        occurred_at=occurred_at or _now(),
        identity_status=status,
        identity_note=note,
        verified_by_id=actor.id if status == IdentityStatus.HUMAN_VERIFIED.value else None,
        verified_at=_now() if status == IdentityStatus.HUMAN_VERIFIED.value else None,
        recorded_by_id=actor.id,
        extra={
            "declined": declined,
            "candidate_supplier_id": s.id,
            "candidate_contact_id": contact.id if contact else None,
        },
    )
    db.add(comm)
    db.flush()
    _store_attachments(db, comm, attachments, actor)
    if trusted:
        _apply_to_rfq(db, comm)
    else:
        notify(
            db,
            users_with_permission(db, P.SUPPLIERS_VERIFY.value),
            kind="verify_sender",
            title=f"Response for {s.code} needs identity verification",
            body=note,
            link="/inbox",
            exclude=actor.id,
        )
    audit.record(
        db,
        actor=actor,
        action="communication.record",
        entity_type="supplier_communication",
        entity_id=comm.id,
        after={
            "supplier": s.code,
            "channel": comm.channel,
            "kind": comm.kind,
            "identity_status": status,
            "rfq_id": rfq_id,
        },
    )
    db.commit()
    return comm


def verify_communication(
    db: Session,
    *,
    actor: User,
    communication_id: int,
    approve: bool,
    note: str | None,
    supplier_id: int | None = None,
    contact_id: int | None = None,
    rfq_id: int | None = None,
) -> SupplierCommunication:
    """Human routing of an unverified message: attribute it to a supplier (stating how identity
    was confirmed) or mark it as not from a supplier."""
    note = _reason(note, "verifying a message")
    comm = db.execute(
        select(SupplierCommunication)
        .where(SupplierCommunication.id == communication_id)
        .with_for_update(of=SupplierCommunication)
    ).scalar_one_or_none()
    if comm is None:
        raise NotFound("communication_not_found", "Message not found")
    if comm.identity_status not in NEEDS_VERIFICATION:
        raise Conflict("not_pending", f"Message is {comm.identity_status}")
    if comm.recorded_by_id == actor.id:
        raise Forbidden("four_eyes", "You recorded this message; another person must verify it")
    before = {"identity_status": comm.identity_status, "supplier_id": comm.supplier_id}
    if approve:
        sid = supplier_id or (comm.extra or {}).get("candidate_supplier_id")
        if not sid or db.get(Supplier, sid) is None:
            raise DomainError("supplier_required", "Choose the supplier this message is from")
        if contact_id is not None:
            c = db.get(SupplierContact, contact_id)
            if c is None or c.supplier_id != sid:
                raise DomainError("invalid_contact", "Contact does not belong to this supplier")
        comm.supplier_id = sid
        comm.contact_id = contact_id
        comm.identity_status = IdentityStatus.HUMAN_VERIFIED.value
        if rfq_id is not None:
            get(db, rfq_id)
            comm.rfq_id = rfq_id
        elif comm.rfq_id is None:
            comm.rfq_id = _guess_rfq(db, sid, f"{comm.subject or ''}\n{comm.body or ''}")
    else:
        comm.identity_status = IdentityStatus.REJECTED.value
    comm.identity_note = note
    comm.verified_by_id = actor.id
    comm.verified_at = _now()
    db.flush()
    if approve:
        _apply_to_rfq(db, comm)
    audit.record(
        db,
        actor=actor,
        action="communication.verify" if approve else "communication.reject",
        entity_type="supplier_communication",
        entity_id=comm.id,
        before=before,
        after={
            "identity_status": comm.identity_status,
            "supplier_id": comm.supplier_id,
            "rfq_id": comm.rfq_id,
        },
        reason=note,
    )
    db.commit()
    return comm


def link_rfq(db: Session, *, actor: User, communication_id: int, rfq_id: int):
    comm = db.get(SupplierCommunication, communication_id)
    if comm is None:
        raise NotFound("communication_not_found", "Message not found")
    get(db, rfq_id)
    before = comm.rfq_id
    comm.rfq_id = rfq_id
    db.flush()
    _apply_to_rfq(db, comm)
    audit.record(
        db,
        actor=actor,
        action="communication.link_rfq",
        entity_type="supplier_communication",
        entity_id=comm.id,
        before={"rfq_id": before},
        after={"rfq_id": rfq_id},
    )
    db.commit()
    return comm


# ---------------------------------------------------------------- follow-ups
def remind(db: Session, *, actor: User, rfq_id: int, recipient_id: int) -> RfqRecipient:
    rfq = get(db, rfq_id, lock=True)
    r = next((x for x in rfq.recipients if x.id == recipient_id), None)
    if r is None:
        raise NotFound("recipient_not_found", "Recipient not found on this RFQ")
    if rfq.status != RfqStatus.SENT.value or r.response_status != ResponseStatus.AWAITING.value:
        raise Conflict("not_awaiting", "This supplier is not awaiting a reminder")
    _bump_reminder(db, r)
    audit.record(
        db,
        actor=actor,
        action="rfq.remind",
        entity_type="rfq",
        entity_id=rfq.id,
        after={
            "supplier": r.supplier.code,
            "channel": r.channel,
            "reminder_count": r.reminder_count,
        },
    )
    queued = [r.id] if r.channel == Channel.EMAIL.value else []
    if not queued:
        subject, body = message(rfq, r, CommKind.REMINDER.value)
        db.add(
            SupplierCommunication(
                supplier_id=r.supplier_id,
                contact_id=r.contact_id,
                rfq_id=rfq.id,
                direction=Direction.OUTBOUND.value,
                channel=r.channel,
                kind=CommKind.REMINDER.value,
                recipient=_destination(r),
                subject=subject,
                body=body + "\n\n[Follow-up done manually by employee]",
                occurred_at=_now(),
                identity_status=IdentityStatus.INTERNAL.value,
                recorded_by_id=actor.id,
            )
        )
    db.commit()
    _enqueue(queued, CommKind.REMINDER.value)
    return r


def _bump_reminder(db: Session, r: RfqRecipient) -> None:
    hours = int(settings_svc.get(db, "rfq.reminder_interval_hours"))
    r.reminder_count += 1
    r.last_reminder_at = _now()
    r.follow_up_due_at = _now() + timedelta(hours=hours)


def run_followups(db: Session, now: datetime | None = None) -> dict:
    """Periodic task: automatic email reminders up to the configured maximum; manual channels
    and exhausted reminders are escalated to the RFQ owner and procurement managers."""
    now = now or _now()
    max_auto = int(settings_svc.get(db, "rfq.max_auto_reminders"))
    due = db.scalars(
        select(RfqRecipient)
        .join(Rfq, Rfq.id == RfqRecipient.rfq_id)
        .where(
            Rfq.status == RfqStatus.SENT.value,
            RfqRecipient.response_status == ResponseStatus.AWAITING.value,
            RfqRecipient.follow_up_due_at <= now,
        )
        .with_for_update(of=RfqRecipient, skip_locked=True)
    ).all()
    emailed, escalated = [], 0
    for r in due:
        auto = (
            r.channel == Channel.EMAIL.value
            and r.send_status == SendStatus.SENT.value
            and r.reminder_count < max_auto
        )
        _bump_reminder(db, r)
        if auto:
            emailed.append(r.id)
            continue
        escalated += 1
        notify(
            db,
            [r.rfq.created_by_id, *users_with_permission(db, P.SUPPLIERS_VERIFY.value)],
            kind="rfq_overdue",
            title=f"{r.rfq.number}: no response from {r.supplier.code}",
            body=f"Follow up by {r.channel.lower()} (reminders so far: {r.reminder_count - 1}).",
            link=_link(r.rfq),
        )
    db.commit()
    _enqueue(emailed, CommKind.REMINDER.value)
    return {"emailed": len(emailed), "escalated": escalated}
