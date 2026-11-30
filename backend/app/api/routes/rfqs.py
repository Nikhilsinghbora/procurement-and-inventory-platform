import hmac
import json
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, Header, Query, UploadFile
from fastapi.responses import Response
from sqlalchemy import func, select

from app.api.deps import DB, require
from app.core.config import get_settings
from app.core.errors import DomainError, Forbidden, NotFound
from app.core.rbac import P
from app.models import (
    NEEDS_VERIFICATION,
    Channel,
    CommKind,
    CommunicationAttachment,
    Rfq,
    SupplierCommunication,
    User,
)
from app.schemas import (
    CommunicationOut,
    InboundIn,
    LinkRfqIn,
    NoteIn,
    Page,
    ReasonIn,
    RfqIn,
    RfqOut,
    VerifyCommIn,
)
from app.services import rfqs as svc
from app.services import storage

router = APIRouter(tags=["rfqs"])
Reader = Annotated[User, Depends(require(P.PROCUREMENT_READ))]
Manager = Annotated[User, Depends(require(P.RFQ_MANAGE))]
Verifier = Annotated[User, Depends(require(P.SUPPLIERS_VERIFY))]
SupplierReader = Annotated[User, Depends(require(P.SUPPLIERS_READ))]

MAX_FILE = 20 * 1024 * 1024


def _read_files(files: list[UploadFile] | None) -> list[tuple[str, str, bytes]]:
    out = []
    for f in files or []:
        data = f.file.read(MAX_FILE + 1)
        if len(data) > MAX_FILE:
            raise DomainError("file_too_large", f"{f.filename} exceeds 20 MB")
        if data:
            out.append((f.filename or "attachment", f.content_type or "", data))
    return out


@router.get("/rfqs", response_model=Page[RfqOut])
def list_rfqs(
    db: DB,
    _: Reader,
    status: list[str] = Query(default=[]),
    requirement_id: int | None = None,
    limit: int = Query(50, le=500),
    offset: int = 0,
):
    stmt = select(Rfq)
    if status:
        stmt = stmt.where(Rfq.status.in_(status))
    if requirement_id:
        stmt = stmt.where(Rfq.requirement_id == requirement_id)
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
    items = db.scalars(stmt.order_by(Rfq.id.desc()).limit(limit).offset(offset)).all()
    return Page(items=items, total=total, limit=limit, offset=offset)


@router.post("/rfqs", response_model=RfqOut, status_code=201)
def create_rfq(body: RfqIn, db: DB, user: Manager):
    data = body.model_dump()
    data["recipients"] = [r.model_dump() for r in body.recipients]
    return svc.create(db, actor=user, **data)


@router.get("/rfqs/{rid}", response_model=RfqOut)
def get_rfq(rid: int, db: DB, _: Reader):
    return svc.get(db, rid)


@router.get("/rfqs/{rid}/preview")
def preview(rid: int, db: DB, _: Reader, recipient_id: int | None = None):
    rfq = svc.get(db, rid)
    r = next((x for x in rfq.recipients if x.id == recipient_id), None) or (
        rfq.recipients[0] if rfq.recipients else None
    )
    if r is None:
        raise NotFound("recipient_not_found", "No recipients")
    subject, body = svc.message(rfq, r)
    return {"subject": subject, "body": body, "destination": svc._destination(r)}


@router.post("/rfqs/{rid}/send", response_model=RfqOut)
def send(rid: int, db: DB, user: Manager):
    return svc.send(db, actor=user, rfq_id=rid)


@router.post("/rfqs/{rid}/recipients/{rcp}/mark-sent", response_model=RfqOut)
def mark_sent(rid: int, rcp: int, body: NoteIn, db: DB, user: Manager):
    return svc.mark_sent(db, actor=user, rfq_id=rid, recipient_id=rcp, note=body.note)


@router.post("/rfqs/{rid}/recipients/{rcp}/remind", response_model=RfqOut)
def remind(rid: int, rcp: int, db: DB, user: Manager):
    svc.remind(db, actor=user, rfq_id=rid, recipient_id=rcp)
    db.expire_all()
    return svc.get(db, rid)


@router.post("/rfqs/{rid}/close", response_model=RfqOut)
def close(rid: int, body: NoteIn, db: DB, user: Manager):
    return svc.close(db, actor=user, rfq_id=rid, reason=body.note)


@router.post("/rfqs/{rid}/cancel", response_model=RfqOut)
def cancel(rid: int, body: ReasonIn, db: DB, user: Manager):
    return svc.cancel(db, actor=user, rfq_id=rid, reason=body.reason)


@router.get("/rfqs/{rid}/communications", response_model=list[CommunicationOut])
def rfq_comms(rid: int, db: DB, _: Reader):
    return db.scalars(
        select(SupplierCommunication)
        .where(SupplierCommunication.rfq_id == rid)
        .order_by(SupplierCommunication.occurred_at.desc())
    ).all()


@router.post("/rfqs/{rid}/responses", response_model=CommunicationOut, status_code=201)
def record_response(
    rid: int,
    db: DB,
    user: Manager,
    supplier_id: Annotated[int, Form()],
    channel: Annotated[Channel, Form()],
    body: Annotated[str, Form()] = "",
    kind: Annotated[CommKind, Form()] = CommKind.RESPONSE,
    contact_id: Annotated[int | None, Form()] = None,
    subject: Annotated[str | None, Form()] = None,
    occurred_at: Annotated[datetime | None, Form()] = None,
    declined: Annotated[bool, Form()] = False,
    verification_note: Annotated[str | None, Form()] = None,
    files: Annotated[list[UploadFile] | None, File()] = None,
):
    """Manual entry: phone-call outcome, portal response, or a document received elsewhere."""
    return svc.record_manual(
        db,
        actor=user,
        rfq_id=rid,
        supplier_id=supplier_id,
        channel=channel,
        kind=kind,
        body=body,
        contact_id=contact_id,
        subject=subject,
        occurred_at=occurred_at,
        declined=declined,
        verification_note=verification_note,
        attachments=_read_files(files),
    )


# ---------------- communications inbox ----------------
@router.get("/communications", response_model=Page[CommunicationOut])
def list_comms(
    db: DB,
    _: SupplierReader,
    needs_verification: bool = False,
    unlinked: bool = False,
    limit: int = Query(50, le=500),
    offset: int = 0,
):
    stmt = select(SupplierCommunication)
    if needs_verification:
        stmt = stmt.where(SupplierCommunication.identity_status.in_(NEEDS_VERIFICATION))
    if unlinked:
        stmt = stmt.where(
            SupplierCommunication.rfq_id.is_(None), SupplierCommunication.direction == "INBOUND"
        )
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
    items = db.scalars(
        stmt.order_by(SupplierCommunication.occurred_at.desc()).limit(limit).offset(offset)
    ).all()
    return Page(items=items, total=total, limit=limit, offset=offset)


@router.post("/communications/{cid}/verify", response_model=CommunicationOut)
def verify_comm(cid: int, body: VerifyCommIn, db: DB, user: Verifier):
    return svc.verify_communication(db, actor=user, communication_id=cid, **body.model_dump())


@router.post("/communications/{cid}/link-rfq", response_model=CommunicationOut)
def link_rfq(cid: int, body: LinkRfqIn, db: DB, user: Manager):
    return svc.link_rfq(db, actor=user, communication_id=cid, rfq_id=body.rfq_id)


@router.get("/attachments/{aid}")
def download_attachment(aid: int, db: DB, _: SupplierReader):
    a = db.get(CommunicationAttachment, aid)
    if a is None:
        raise NotFound("attachment_not_found", "Attachment not found")
    safe = a.filename.replace('"', "")
    return Response(
        storage.load(a.storage_key),
        media_type=a.content_type,
        headers={"Content-Disposition": f'attachment; filename="{safe}"'},
    )


# ---------------- provider webhook ----------------
def _check_secret(secret: str | None) -> None:
    expected = get_settings().inbound_webhook_secret
    if not expected:
        raise Forbidden("webhook_disabled", "Inbound webhook is not configured")
    if not secret or not hmac.compare_digest(secret, expected):
        raise Forbidden("bad_webhook_secret", "Invalid webhook secret")


@router.post("/integrations/inbound", response_model=CommunicationOut, status_code=201)
def inbound_webhook(
    db: DB,
    x_webhook_secret: Annotated[str | None, Header()] = None,
    payload: Annotated[str, Form()] = "",
    files: Annotated[list[UploadFile] | None, File()] = None,
):
    """Provider-agnostic inbound endpoint (an adapter per email/WhatsApp provider maps its
    webhook into this shape). `payload` is a JSON InboundIn; attachments as files."""
    _check_secret(x_webhook_secret)
    try:
        data = InboundIn.model_validate(json.loads(payload or "{}"))
    except ValueError as e:
        raise DomainError("invalid_payload", f"Invalid inbound payload: {e}") from None
    return svc.inbound(
        db,
        channel=data.channel,
        sender=data.sender,
        body=data.body,
        subject=data.subject,
        external_message_id=data.message_id,
        occurred_at=data.occurred_at,
        attachments=_read_files(files),
    )
