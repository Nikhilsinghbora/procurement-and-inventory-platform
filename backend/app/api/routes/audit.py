from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select

from app.api.deps import DB, require
from app.core.rbac import P
from app.models import AuditLog, User
from app.schemas import AuditOut, Page

router = APIRouter(tags=["audit"])


@router.get("/audit-logs", response_model=Page[AuditOut])
def list_audit(
    db: DB,
    _: Annotated[User, Depends(require(P.AUDIT_READ))],
    entity_type: str | None = None,
    entity_id: str | None = None,
    actor_id: int | None = None,
    action: str | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    limit: int = Query(100, le=500),
    offset: int = 0,
):
    stmt = select(AuditLog)
    if entity_type:
        stmt = stmt.where(AuditLog.entity_type == entity_type)
    if entity_id:
        stmt = stmt.where(AuditLog.entity_id == entity_id)
    if actor_id:
        stmt = stmt.where(AuditLog.actor_id == actor_id)
    if action:
        stmt = stmt.where(AuditLog.action.startswith(action))
    if date_from:
        stmt = stmt.where(AuditLog.occurred_at >= date_from)
    if date_to:
        stmt = stmt.where(AuditLog.occurred_at < date_to)
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
    rows = db.scalars(stmt.order_by(AuditLog.id.desc()).limit(limit).offset(offset)).all()
    items = [
        AuditOut.model_validate(r).model_copy(
            update={"actor_name": r.actor.full_name if r.actor else None}
        )
        for r in rows
    ]
    return Page(items=items, total=total, limit=limit, offset=offset)
