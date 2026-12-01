import json
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile
from fastapi.responses import Response
from pydantic import ValidationError
from sqlalchemy import func, select

from app.api.deps import DB, IdempotencyKey, require
from app.core.errors import DomainError, NotFound
from app.core.rbac import P
from app.models import (
    CreditNote,
    GoodsReceipt,
    InspectionEvidence,
    InvoiceApproval,
    InvoicePayment,
    ReplacementCase,
    SupplierInvoice,
    User,
)
from app.schemas import (
    CaseOut,
    CloseCaseIn,
    CommitmentIn,
    CreditNoteOut,
    CreditNoteRecordIn,
    CreditNoteRequestIn,
    ExtendIn,
    InspectionIn,
    InvoiceApprovalOut,
    InvoiceDetailOut,
    InvoiceIn,
    InvoiceOut,
    NoteIn,
    Page,
    PaymentIn,
    PoOut,
    ReasonIn,
    ReceiptIn,
    ReceiptOut,
    ReplacementReceiptIn,
    ReturnIn,
    ShortCloseIn,
)
from app.services import invoices, purchasing, receiving, storage

router = APIRouter(tags=["receiving"])
PoReader = Annotated[User, Depends(require(P.PO_READ))]
Receiver = Annotated[User, Depends(require(P.RECEIPTS_CREATE))]
Inspector = Annotated[User, Depends(require(P.QUALITY_INSPECT))]
CaseManager = Annotated[User, Depends(require(P.REPLACEMENT_MANAGE))]
InvReader = Annotated[User, Depends(require(P.INVOICES_READ))]
InvManager = Annotated[User, Depends(require(P.INVOICES_MANAGE))]
InvApprover = Annotated[User, Depends(require(P.INVOICES_APPROVE))]

MAX_FILE = 20 * 1024 * 1024


def _name(db, uid):
    u = db.get(User, uid) if uid else None
    return u.full_name if u else None


def _files(files: list[UploadFile] | None) -> list[tuple[str, str, bytes]]:
    out = []
    for f in files or []:
        data = f.file.read(MAX_FILE + 1)
        if len(data) > MAX_FILE:
            raise DomainError("file_too_large", f"{f.filename} exceeds 20 MB")
        if data:
            out.append((f.filename or "file", f.content_type or "", data))
    return out


def _names(db, ids) -> dict[int, str]:
    """User names for a page in one query (the identity map holds rows only weakly, so
    per-row db.get() re-queried the same users)."""
    ids = {i for i in ids if i}
    if not ids:
        return {}
    return dict(db.execute(select(User.id, User.full_name).where(User.id.in_(ids))).all())


def _receipt_out(db, g: GoodsReceipt, names: dict[int, str] | None = None) -> ReceiptOut:
    name = (lambda uid: names.get(uid)) if names is not None else (lambda uid: _name(db, uid))
    o = ReceiptOut.model_validate(g)
    o.po_number = g.po.number
    o.received_by_name = name(g.received_by_id)
    if o.inspection:
        o.inspection.inspector_name = name(g.inspection.inspector_id)
    return o


def _case_out(c: ReplacementCase) -> CaseOut:
    o = CaseOut.model_validate(c)
    o.po_number = c.po.number
    return o


# ---------------------------------------------------------------- receipts
@router.get("/receipts", response_model=Page[ReceiptOut])
def list_receipts(
    db: DB,
    _: PoReader,
    status: list[str] = Query(default=[]),
    po_id: int | None = None,
    kind: str | None = None,
    limit: int = Query(50, le=500),
    offset: int = 0,
):
    stmt = select(GoodsReceipt)
    if status:
        stmt = stmt.where(GoodsReceipt.status.in_(status))
    if po_id:
        stmt = stmt.where(GoodsReceipt.po_id == po_id)
    if kind:
        stmt = stmt.where(GoodsReceipt.kind == kind)
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
    rows = db.scalars(stmt.order_by(GoodsReceipt.id.desc()).limit(limit).offset(offset)).all()
    uids = [g.received_by_id for g in rows]
    uids += [g.inspection.inspector_id for g in rows if g.inspection]
    names = _names(db, uids)
    return Page(
        items=[_receipt_out(db, g, names) for g in rows], total=total, limit=limit, offset=offset
    )


@router.post("/receipts", response_model=ReceiptOut, status_code=201)
def create_receipt(body: ReceiptIn, db: DB, user: Receiver, idem: IdempotencyKey = None):
    data = body.model_dump()
    g = receiving.create_receipt(db, actor=user, idempotency_key=idem, **data)
    return _receipt_out(db, g)


@router.get("/receipts/{gid}", response_model=ReceiptOut)
def get_receipt(gid: int, db: DB, _: PoReader):
    return _receipt_out(db, receiving.get_receipt(db, gid))


@router.post("/receipts/{gid}/cancel", response_model=ReceiptOut)
def cancel_receipt(gid: int, body: ReasonIn, db: DB, user: Receiver):
    return _receipt_out(
        db, receiving.cancel_receipt(db, actor=user, grn_id=gid, reason=body.reason)
    )


@router.post("/receipts/{gid}/inspection", response_model=ReceiptOut)
def inspect(
    gid: int,
    db: DB,
    user: Inspector,
    payload: Annotated[str, Form()],
    files: Annotated[list[UploadFile] | None, File()] = None,
):
    try:
        body = InspectionIn.model_validate(json.loads(payload))
    except (ValueError, ValidationError) as e:
        raise DomainError("invalid_payload", f"Invalid inspection payload: {e}") from None
    g = receiving.inspect(
        db,
        actor=user,
        grn_id=gid,
        lines=[x.model_dump() for x in body.lines],
        notes=body.notes,
        checks=body.checks,
        files=_files(files),
    )
    return _receipt_out(db, g)


@router.get("/inspection-evidence/{eid}")
def evidence(eid: int, db: DB, _: PoReader):
    e = db.get(InspectionEvidence, eid)
    if e is None:
        raise NotFound("evidence_not_found", "Evidence not found")
    return Response(
        content=storage.load(e.storage_key),
        media_type=e.content_type,
        headers={"Content-Disposition": f'attachment; filename="{e.filename}"'},
    )


@router.get("/purchase-orders/{po_id}/receiving")
def po_receiving(po_id: int, db: DB, _: PoReader):
    po = purchasing.get_po(db, po_id)
    lines = receiving.po_lines(db, po)
    receipts = db.scalars(
        select(GoodsReceipt).where(GoodsReceipt.po_id == po.id).order_by(GoodsReceipt.id)
    ).all()
    cases = db.scalars(
        select(ReplacementCase).where(ReplacementCase.po_id == po.id).order_by(ReplacementCase.id)
    ).all()
    return {
        "po_status": po.status,
        "short_closed": po.short_closed_by_id is not None,
        "close_reason": po.close_reason,
        "lines": [
            {k: (str(v) if hasattr(v, "quantize") else v) for k, v in r.items()}
            for r in lines.values()
        ],
        "receipts": [_receipt_out(db, g).model_dump(mode="json") for g in receipts],
        "cases": [_case_out(c).model_dump(mode="json") for c in cases],
    }


@router.post("/purchase-orders/{po_id}/short-close", response_model=PoOut)
def short_close(po_id: int, body: ShortCloseIn, db: DB, user: CaseManager):
    po = receiving.short_close_po(
        db, actor=user, po_id=po_id, reason=body.reason, create_requirement=body.create_requirement
    )
    o = PoOut.model_validate(po)
    o.total = po.current.total
    return o


# ---------------------------------------------------------------- replacement cases
@router.get("/replacement-cases", response_model=Page[CaseOut])
def list_cases(
    db: DB,
    _: PoReader,
    status: list[str] = Query(default=[]),
    po_id: int | None = None,
    limit: int = Query(50, le=500),
    offset: int = 0,
):
    stmt = select(ReplacementCase)
    if status:
        stmt = stmt.where(ReplacementCase.status.in_(status))
    if po_id:
        stmt = stmt.where(ReplacementCase.po_id == po_id)
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
    rows = db.scalars(stmt.order_by(ReplacementCase.id.desc()).limit(limit).offset(offset)).all()
    return Page(items=[_case_out(c) for c in rows], total=total, limit=limit, offset=offset)


@router.get("/replacement-cases/{cid}", response_model=CaseOut)
def get_case(cid: int, db: DB, _: PoReader):
    return _case_out(receiving.get_case(db, cid))


@router.post("/replacement-cases/{cid}/commitment", response_model=CaseOut)
def commitment(cid: int, body: CommitmentIn, db: DB, user: CaseManager):
    return _case_out(receiving.record_commitment(db, actor=user, case_id=cid, **body.model_dump()))


@router.post("/replacement-cases/{cid}/extend", response_model=CaseOut)
def extend(cid: int, body: ExtendIn, db: DB, user: CaseManager):
    return _case_out(
        receiving.extend_deadline(
            db, actor=user, case_id=cid, new_deadline=body.deadline, reason=body.reason
        )
    )


@router.post("/replacement-cases/{cid}/receipts", response_model=ReceiptOut, status_code=201)
def replacement_receipt(
    cid: int, body: ReplacementReceiptIn, db: DB, user: Receiver, idem: IdempotencyKey = None
):
    case = receiving.get_case(db, cid)
    g = receiving.create_receipt(
        db,
        actor=user,
        po_id=case.po_id,
        warehouse_id=body.warehouse_id or case.warehouse_id,
        delivery_date=body.delivery_date,
        lines=[
            {"po_line_no": case.po_line_no, "quantity": body.quantity, "batch_no": body.batch_no}
        ],
        supplier_delivery_ref=body.supplier_delivery_ref,
        notes=body.notes,
        replacement_case_id=cid,
        idempotency_key=idem,
    )
    return _receipt_out(db, g)


@router.post("/replacement-cases/{cid}/return", response_model=CaseOut)
def return_goods(cid: int, body: ReturnIn, db: DB, user: Receiver):
    return _case_out(
        receiving.return_to_supplier(
            db, actor=user, case_id=cid, quantity=body.quantity, note=body.note
        )
    )


@router.post("/replacement-cases/{cid}/close", response_model=CaseOut)
def close_case(cid: int, body: CloseCaseIn, db: DB, user: CaseManager):
    return _case_out(
        receiving.close_case(
            db, actor=user, case_id=cid, note=body.note, create_requirement=body.create_requirement
        )
    )


# ---------------------------------------------------------------- invoices
def _invoice_out(db, inv: SupplierInvoice, rec: dict | None = None) -> InvoiceOut:
    o = InvoiceOut.model_validate(inv)
    o.po_number = inv.po.number
    if rec is not None:
        o.disputed_total = rec["disputed_total"]
        o.payable_total = rec["payable_total"]
    return o


def _invoice_detail(db, inv: SupplierInvoice) -> InvoiceDetailOut:
    rec = invoices.reconcile(db, inv) if inv.status != "REJECTED" else {}
    base = _invoice_out(db, inv, rec or None).model_dump()
    approvals = []
    for a in db.scalars(
        select(InvoiceApproval)
        .where(InvoiceApproval.invoice_id == inv.id)
        .order_by(InvoiceApproval.id)
    ):
        o = InvoiceApprovalOut.model_validate(a)
        o.approver_name = _name(db, a.approved_by_id)
        approvals.append(o)
    return InvoiceDetailOut(
        **base,
        reconciliation=json.loads(json.dumps(rec, default=str)),
        approvals=approvals,
        payments=db.scalars(
            select(InvoicePayment)
            .where(InvoicePayment.invoice_id == inv.id)
            .order_by(InvoicePayment.id)
        ).all(),
        credit_notes=db.scalars(
            select(CreditNote).where(CreditNote.invoice_id == inv.id).order_by(CreditNote.id)
        ).all(),
    )


@router.get("/invoices", response_model=Page[InvoiceOut])
def list_invoices(
    db: DB,
    _: InvReader,
    status: list[str] = Query(default=[]),
    payment_status: list[str] = Query(default=[]),
    po_id: int | None = None,
    supplier_id: int | None = None,
    limit: int = Query(50, le=500),
    offset: int = 0,
):
    stmt = select(SupplierInvoice)
    if status:
        stmt = stmt.where(SupplierInvoice.status.in_(status))
    if payment_status:
        stmt = stmt.where(SupplierInvoice.payment_status.in_(payment_status))
    if po_id:
        stmt = stmt.where(SupplierInvoice.po_id == po_id)
    if supplier_id:
        stmt = stmt.where(SupplierInvoice.supplier_id == supplier_id)
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
    rows = db.scalars(stmt.order_by(SupplierInvoice.id.desc()).limit(limit).offset(offset)).all()
    recs = invoices.reconcile_many(db, [r.po for r in rows])
    return Page(
        items=[_invoice_out(db, r, recs.get(r.id)) for r in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post("/invoices", response_model=InvoiceDetailOut, status_code=201)
def record_invoice(
    db: DB,
    user: InvManager,
    payload: Annotated[str, Form()],
    file: Annotated[UploadFile | None, File()] = None,
):
    try:
        body = InvoiceIn.model_validate(json.loads(payload))
    except (ValueError, ValidationError) as e:
        raise DomainError("invalid_payload", f"Invalid invoice payload: {e}") from None
    f = _files([file] if file else None)
    data = body.model_dump()
    data["lines"] = [ln for ln in data["lines"]]
    inv = invoices.record(db, actor=user, file=f[0] if f else None, **data)
    return _invoice_detail(db, inv)


@router.get("/invoices/{iid}", response_model=InvoiceDetailOut)
def get_invoice(iid: int, db: DB, _: InvReader):
    return _invoice_detail(db, invoices.get(db, iid))


@router.get("/invoices/{iid}/attachment")
def invoice_attachment(iid: int, db: DB, _: InvReader):
    inv = invoices.get(db, iid)
    if not inv.attachment_key:
        raise NotFound("attachment_not_found", "No invoice document")
    return Response(
        content=storage.load(inv.attachment_key),
        media_type="application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="{inv.attachment_name}"'},
    )


@router.post("/invoices/{iid}/approve", response_model=InvoiceDetailOut)
def approve_invoice(iid: int, body: NoteIn, db: DB, user: InvApprover):
    return _invoice_detail(db, invoices.approve(db, actor=user, invoice_id=iid, note=body.note))


@router.post("/invoices/{iid}/reject", response_model=InvoiceDetailOut)
def reject_invoice(iid: int, body: ReasonIn, db: DB, user: InvManager):
    return _invoice_detail(db, invoices.reject(db, actor=user, invoice_id=iid, reason=body.reason))


@router.post("/invoices/{iid}/payments", response_model=InvoiceDetailOut)
def record_payment(iid: int, body: PaymentIn, db: DB, user: InvManager):
    return _invoice_detail(
        db, invoices.record_payment(db, actor=user, invoice_id=iid, **body.model_dump())
    )


@router.post("/invoices/{iid}/credit-notes", response_model=CreditNoteOut, status_code=201)
def request_credit_note(iid: int, body: CreditNoteRequestIn, db: DB, user: InvManager):
    return invoices.request_credit_note(db, actor=user, invoice_id=iid, **body.model_dump())


@router.get("/credit-notes", response_model=Page[CreditNoteOut])
def list_credit_notes(
    db: DB,
    _: InvReader,
    status: list[str] = Query(default=[]),
    limit: int = Query(50, le=500),
    offset: int = 0,
):
    stmt = select(CreditNote)
    if status:
        stmt = stmt.where(CreditNote.status.in_(status))
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
    rows = db.scalars(stmt.order_by(CreditNote.id.desc()).limit(limit).offset(offset)).all()
    return Page(items=rows, total=total, limit=limit, offset=offset)


@router.post("/credit-notes/{cid}/record", response_model=CreditNoteOut)
def record_credit_note(cid: int, body: CreditNoteRecordIn, db: DB, user: InvManager):
    return invoices.record_credit_note(db, actor=user, credit_note_id=cid, **body.model_dump())
