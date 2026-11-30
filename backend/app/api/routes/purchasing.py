from typing import Annotated

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from sqlalchemy import func, select

from app.api.deps import DB, CurrentUser, require
from app.core.errors import NotFound
from app.core.rbac import P
from app.models import (
    PurchaseOrder,
    PurchaseOrderAmendment,
    PurchaseProposal,
    PurchaseRecommendation,
    User,
)
from app.models.purchasing import Quotation
from app.schemas import (
    AmendmentIn,
    AmendmentOut,
    ApprovalOut,
    DecisionIn,
    ExtractIn,
    NoteIn,
    Page,
    PoDetailOut,
    PoOut,
    ProposalIn,
    ProposalOut,
    QuotationDetailOut,
    QuotationManualIn,
    QuotationOut,
    QuotationUpdateIn,
    ReasonIn,
    RecommendationOut,
    ValidateQuotationIn,
)
from app.services import ai, purchasing, quotations, recommendations

router = APIRouter(tags=["purchasing"])
Reader = Annotated[User, Depends(require(P.PROCUREMENT_READ))]
QManager = Annotated[User, Depends(require(P.QUOTATIONS_MANAGE))]
Proposer = Annotated[User, Depends(require(P.PURCHASE_PROPOSE))]
PoReader = Annotated[User, Depends(require(P.PO_READ))]
PoManager = Annotated[User, Depends(require(P.PO_MANAGE))]
PoAmender = Annotated[User, Depends(require(P.PO_AMEND))]

HEADER_KEYS = set(QuotationUpdateIn.model_fields) - {"row_version", "items", "reason"}


def _name(db, uid: int | None) -> str | None:
    u = db.get(User, uid) if uid else None
    return u.full_name if u else None


@router.get("/ai/status")
def ai_status(_: CurrentUser):
    return {"enabled": ai.enabled(), "model": ai.model_name() if ai.enabled() else None}


# ---------------------------------------------------------------- quotations
@router.get("/quotations", response_model=Page[QuotationOut])
def list_quotations(
    db: DB,
    _: Reader,
    requirement_id: int | None = None,
    rfq_id: int | None = None,
    supplier_id: int | None = None,
    status: list[str] = Query(default=[]),
    limit: int = Query(50, le=500),
    offset: int = 0,
):
    stmt = select(Quotation)
    if requirement_id:
        stmt = stmt.where(Quotation.requirement_id == requirement_id)
    if rfq_id:
        stmt = stmt.where(Quotation.rfq_id == rfq_id)
    if supplier_id:
        stmt = stmt.where(Quotation.supplier_id == supplier_id)
    if status:
        stmt = stmt.where(Quotation.status.in_(status))
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
    items = db.scalars(stmt.order_by(Quotation.id.desc()).limit(limit).offset(offset)).all()
    return Page(items=items, total=total, limit=limit, offset=offset)


def _detail(q: Quotation) -> QuotationDetailOut:
    base = QuotationOut.model_validate(q).model_dump()
    return QuotationDetailOut(
        **base,
        extraction=q.extraction or {},
        requirement_number=q.requirement.number,
        material=q.requirement.material,
        requested_quantity=quotations.requested_quantity(q),
        rfq_number=q.rfq.number if q.rfq else None,
    )


@router.post("/quotations/extract", response_model=QuotationDetailOut, status_code=201)
def extract(body: ExtractIn, db: DB, user: QManager):
    q = quotations.extract_from_communication(db, actor=user, **body.model_dump())
    db.expire_all()
    return _detail(quotations.get(db, q.id))


@router.post("/quotations", response_model=QuotationDetailOut, status_code=201)
def create_manual(body: QuotationManualIn, db: DB, user: QManager):
    data = body.model_dump()
    header = {k: data[k] for k in HEADER_KEYS if data.get(k) is not None}
    q = quotations.create_manual(
        db,
        actor=user,
        rfq_id=body.rfq_id,
        supplier_id=body.supplier_id,
        communication_id=body.communication_id,
        header=header,
        items=data["items"],
    )
    return _detail(q)


@router.get("/quotations/{qid}", response_model=QuotationDetailOut)
def get_quotation(qid: int, db: DB, _: Reader):
    return _detail(quotations.get(db, qid))


@router.put("/quotations/{qid}", response_model=QuotationDetailOut)
def update_quotation(qid: int, body: QuotationUpdateIn, db: DB, user: QManager):
    data = body.model_dump(exclude_unset=True)
    header = {k: v for k, v in data.items() if k in HEADER_KEYS}
    q = quotations.update(
        db,
        actor=user,
        quotation_id=qid,
        row_version=body.row_version,
        header=header,
        items=data.get("items"),
        reason=body.reason,
    )
    return _detail(q)


@router.post("/quotations/{qid}/validate", response_model=QuotationDetailOut)
def validate_quotation(qid: int, body: ValidateQuotationIn, db: DB, user: QManager):
    return _detail(quotations.validate(db, actor=user, quotation_id=qid, **body.model_dump()))


@router.post("/quotations/{qid}/reject", response_model=QuotationDetailOut)
def reject_quotation(qid: int, body: ReasonIn, db: DB, user: QManager):
    return _detail(quotations.reject(db, actor=user, quotation_id=qid, reason=body.reason))


@router.post("/quotations/{qid}/re-extract", response_model=QuotationDetailOut)
def re_extract(qid: int, db: DB, user: QManager):
    quotations.retry_extraction(db, actor=user, quotation_id=qid)
    db.expire_all()
    return _detail(quotations.get(db, qid))


# ---------------------------------------------------------------- comparison / recommendation
@router.get("/requirements/{rid}/comparison")
def comparison(rid: int, db: DB, _: Reader):
    return recommendations.comparison(db, rid)


@router.get("/requirements/{rid}/comparison.xlsx")
def comparison_xlsx(rid: int, db: DB, _: Reader):
    name, data = recommendations.comparison_xlsx(db, rid)
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


@router.post(
    "/requirements/{rid}/recommendations", response_model=RecommendationOut, status_code=201
)
def recommend(rid: int, db: DB, user: Proposer):
    return recommendations.recommend(db, actor=user, requirement_id=rid)


@router.get("/requirements/{rid}/recommendations", response_model=list[RecommendationOut])
def list_recommendations(rid: int, db: DB, _: Reader):
    return db.scalars(
        select(PurchaseRecommendation)
        .where(PurchaseRecommendation.requirement_id == rid)
        .order_by(PurchaseRecommendation.id.desc())
        .limit(20)
    ).all()


@router.get("/recommendations/{rec_id}", response_model=RecommendationOut)
def get_recommendation(rec_id: int, db: DB, _: Reader):
    r = db.get(PurchaseRecommendation, rec_id)
    if r is None:
        raise NotFound("recommendation_not_found", "Recommendation not found")
    return r


# ---------------------------------------------------------------- proposals / approvals
def _approvals(db, rows) -> list[ApprovalOut]:
    out = []
    for a in rows:
        o = ApprovalOut.model_validate(a)
        o.approver_name = _name(db, a.approver_id)
        out.append(o)
    return out


def _proposal_out(db, p: PurchaseProposal, user: User | None = None) -> ProposalOut:
    pos = db.scalars(select(PurchaseOrder).where(PurchaseOrder.proposal_id == p.id)).all()
    can = False
    if user is not None and p.status == "PENDING_APPROVAL":
        can = p.submitted_by_id != user.id and purchasing.user_level(user) >= p.required_level
    return ProposalOut(
        id=p.id,
        number=p.number,
        requirement_id=p.requirement_id,
        requirement_number=p.requirement.number,
        material=p.requirement.material,
        requirement_quantity=p.requirement_quantity,
        allocated_quantity=p.allocated_quantity,
        shortfall_reason=p.shortfall_reason,
        recommendation_id=p.recommendation_id,
        recommended_option=p.recommended_option,
        follows_recommendation=p.follows_recommendation,
        override_note=p.override_note,
        total_value=p.total_value,
        currency=p.currency,
        required_level=p.required_level,
        status=p.status,
        submitted_by_id=p.submitted_by_id,
        submitted_by_name=_name(db, p.submitted_by_id) or "",
        submitted_at=p.submitted_at,
        note=p.note,
        decided_at=p.decided_at,
        withdrawn_reason=p.withdrawn_reason,
        lines=p.lines,
        approvals=_approvals(db, p.approvals),
        purchase_orders=[
            {"id": po.id, "number": po.number, "supplier": po.supplier.code, "status": po.status}
            for po in pos
        ],
        can_approve=can,
    )


@router.post("/proposals", response_model=ProposalOut, status_code=201)
def submit_proposal(body: ProposalIn, db: DB, user: Proposer):
    data = body.model_dump()
    p = purchasing.submit(db, actor=user, **data)
    return _proposal_out(db, p, user)


@router.get("/proposals", response_model=Page[ProposalOut])
def list_proposals(
    db: DB,
    user: Reader,
    status: list[str] = Query(default=[]),
    requirement_id: int | None = None,
    limit: int = Query(50, le=500),
    offset: int = 0,
):
    stmt = select(PurchaseProposal)
    if status:
        stmt = stmt.where(PurchaseProposal.status.in_(status))
    if requirement_id:
        stmt = stmt.where(PurchaseProposal.requirement_id == requirement_id)
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
    rows = db.scalars(stmt.order_by(PurchaseProposal.id.desc()).limit(limit).offset(offset)).all()
    return Page(
        items=[_proposal_out(db, p, user) for p in rows], total=total, limit=limit, offset=offset
    )


@router.get("/proposals/{pid}", response_model=ProposalOut)
def get_proposal(pid: int, db: DB, user: CurrentUser):
    if P.PROCUREMENT_READ.value not in user.permission_codes and purchasing.user_level(user) == 0:
        from app.core.errors import Forbidden

        raise Forbidden("permission_denied", "Not allowed")
    return _proposal_out(db, purchasing.get_proposal(db, pid), user)


@router.post("/proposals/{pid}/decision", response_model=ProposalOut)
def decide_proposal(pid: int, body: DecisionIn, db: DB, user: CurrentUser):
    p = purchasing.decide(db, actor=user, proposal_id=pid, approve=body.approve, note=body.note)
    return _proposal_out(db, p, user)


@router.post("/proposals/{pid}/withdraw", response_model=ProposalOut)
def withdraw_proposal(pid: int, body: ReasonIn, db: DB, user: Proposer):
    p = purchasing.withdraw(db, actor=user, proposal_id=pid, reason=body.reason)
    return _proposal_out(db, p, user)


def _amendment_out(db, a: PurchaseOrderAmendment) -> AmendmentOut:
    o = AmendmentOut.model_validate(a)
    o.approvals = _approvals(db, a.approvals)
    return o


@router.get("/approvals/pending")
def pending_approvals(db: DB, user: CurrentUser):
    data = purchasing.pending_for(db, user)
    return {
        "level": purchasing.user_level(user),
        "proposals": [_proposal_out(db, p, user) for p in data["proposals"]],
        "amendments": [
            {
                **_amendment_out(db, a).model_dump(),
                "po_number": a.po.number,
                "supplier": a.po.supplier.code,
            }
            for a in data["amendments"]
        ],
    }


# ---------------------------------------------------------------- purchase orders
def _po_out(po: PurchaseOrder) -> PoOut:
    o = PoOut.model_validate(po)
    o.total = po.current.total
    o.material = po.requirement.material
    o.requirement_number = po.requirement.number
    return o


def _po_detail(db, po: PurchaseOrder) -> PoDetailOut:
    base = _po_out(po).model_dump()
    amends = db.scalars(
        select(PurchaseOrderAmendment)
        .where(PurchaseOrderAmendment.po_id == po.id)
        .order_by(PurchaseOrderAmendment.id.desc())
    ).all()
    prop = db.get(PurchaseProposal, po.proposal_id)
    return PoDetailOut(
        **base,
        revisions=po.revisions,
        amendments=[_amendment_out(db, a) for a in amends],
        terms_intact=purchasing.terms_intact(po),
        proposal_number=prop.number if prop else None,
    )


@router.get("/purchase-orders", response_model=Page[PoOut])
def list_pos(
    db: DB,
    _: PoReader,
    status: list[str] = Query(default=[]),
    supplier_id: int | None = None,
    requirement_id: int | None = None,
    limit: int = Query(50, le=500),
    offset: int = 0,
):
    stmt = select(PurchaseOrder)
    if status:
        stmt = stmt.where(PurchaseOrder.status.in_(status))
    if supplier_id:
        stmt = stmt.where(PurchaseOrder.supplier_id == supplier_id)
    if requirement_id:
        stmt = stmt.where(PurchaseOrder.requirement_id == requirement_id)
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
    rows = db.scalars(stmt.order_by(PurchaseOrder.id.desc()).limit(limit).offset(offset)).all()
    return Page(items=[_po_out(p) for p in rows], total=total, limit=limit, offset=offset)


@router.get("/purchase-orders/{po_id}", response_model=PoDetailOut)
def get_po(po_id: int, db: DB, _: PoReader):
    return _po_detail(db, purchasing.get_po(db, po_id))


@router.get("/purchase-orders/{po_id}/message")
def po_message(po_id: int, db: DB, _: PoReader):
    subject, body = purchasing.po_message(purchasing.get_po(db, po_id))
    return {"subject": subject, "body": body}


@router.post("/purchase-orders/{po_id}/send", response_model=PoDetailOut)
def send_po(po_id: int, db: DB, user: PoManager):
    purchasing.send_po(db, actor=user, po_id=po_id)
    db.expire_all()
    return _po_detail(db, purchasing.get_po(db, po_id))


@router.post("/purchase-orders/{po_id}/mark-sent", response_model=PoDetailOut)
def mark_po_sent(po_id: int, body: NoteIn, db: DB, user: PoManager):
    return _po_detail(db, purchasing.mark_po_sent(db, actor=user, po_id=po_id, note=body.note))


@router.post("/purchase-orders/{po_id}/cancel", response_model=PoDetailOut)
def cancel_po(po_id: int, body: ReasonIn, db: DB, user: PoAmender):
    return _po_detail(db, purchasing.cancel_po(db, actor=user, po_id=po_id, reason=body.reason))


@router.post("/purchase-orders/{po_id}/amendments", response_model=AmendmentOut, status_code=201)
def request_amendment(po_id: int, body: AmendmentIn, db: DB, user: PoAmender):
    data = body.model_dump()
    data["items"] = [i for i in data["items"]]
    a = purchasing.request_amendment(db, actor=user, po_id=po_id, **data)
    return _amendment_out(db, a)


@router.post("/amendments/{aid}/decision", response_model=AmendmentOut)
def decide_amendment(aid: int, body: DecisionIn, db: DB, user: CurrentUser):
    a = purchasing.decide_amendment(
        db, actor=user, amendment_id=aid, approve=body.approve, note=body.note
    )
    return _amendment_out(db, a)
