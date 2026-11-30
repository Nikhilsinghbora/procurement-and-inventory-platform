"""Supplier performance, rating overrides (FR-15) and operational reports (TRD 6.8)."""

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.deps import DB, CurrentUser, require
from app.core.rbac import P
from app.models import Supplier, User
from app.services import performance as svc
from app.services import reports

router = APIRouter(tags=["performance"])
Reader = Annotated[User, Depends(require(P.SUPPLIERS_READ))]
Writer = Annotated[User, Depends(require(P.SUPPLIERS_WRITE))]
Overrider = Annotated[User, Depends(require(P.SUPPLIERS_RATING_OVERRIDE))]


class RatingOverrideIn(BaseModel):
    grade: str | None = Field(None, pattern="^[ABCD]$")  # null clears the active override
    reason: str = Field(min_length=10, max_length=2000)
    valid_until: date | None = None


@router.get("/supplier-ratings")
def ratings(db: DB, _: Reader):
    sups = db.scalars(select(Supplier).order_by(Supplier.code)).all()
    summ = svc.summaries(db, [s.id for s in sups])
    return [
        {"supplier_id": s.id, "supplier_code": s.code, "legal_name": s.legal_name, **summ[s.id]}
        for s in sups
    ]


@router.get("/suppliers/{sid}/performance")
def get_performance(sid: int, db: DB, _: Reader):
    return svc.detail(db, sid)


@router.post("/suppliers/{sid}/performance/recalculate")
def recalculate(sid: int, db: DB, user: Writer):
    return svc.recalculate(db, actor=user, supplier_id=sid)


@router.post("/suppliers/{sid}/performance/explain")
def explain(sid: int, db: DB, user: Writer):
    return svc.explain(db, actor=user, supplier_id=sid)


@router.post("/suppliers/{sid}/rating-override")
def rating_override(sid: int, body: RatingOverrideIn, db: DB, user: Overrider):
    return svc.override(
        db,
        actor=user,
        supplier_id=sid,
        grade=body.grade,
        reason=body.reason,
        valid_until=body.valid_until,
    )


def _check_report(name: str, user: User) -> None:
    if name not in reports.REPORTS:
        raise HTTPException(status.HTTP_404_NOT_FOUND, {"code": "report_not_found"})
    perm = reports.REPORTS[name][1]
    if perm.value not in user.permission_codes:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, {"code": "permission_denied", "missing": [perm.value]}
        )


@router.get("/reports")
def list_reports(user: CurrentUser):
    return [
        {"name": k, "title": t}
        for k, (t, p) in reports.REPORTS.items()
        if p.value in user.permission_codes
    ]


@router.get("/reports/{name}.xlsx")
def report_xlsx(name: str, db: DB, user: CurrentUser):
    _check_report(name, user)
    fname, data = reports.xlsx(db, name)
    return Response(
        data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@router.get("/reports/{name}")
def report(name: str, db: DB, user: CurrentUser):
    _check_report(name, user)
    return reports.build(db, name)
