from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select, update

from app.api.deps import DB, CurrentUser, require
from app.core.rbac import P
from app.models import Notification, User
from app.schemas import NotificationOut, SettingIn, SettingOut
from app.services import settings as svc

router = APIRouter(tags=["system"])


@router.get("/settings", response_model=list[SettingOut])
def list_settings(db: DB, _: CurrentUser):
    return svc.all_settings(db)


@router.put("/settings/{key}", response_model=list[SettingOut])
def put_setting(
    key: str, body: SettingIn, db: DB, user: Annotated[User, Depends(require(P.SETTINGS_MANAGE))]
):
    svc.set_value(db, actor=user, key=key, value=body.value, reason=body.reason)
    return svc.all_settings(db)


@router.get("/notifications")
def my_notifications(
    db: DB, user: CurrentUser, unread_only: bool = False, limit: int = Query(30, le=200)
):
    stmt = select(Notification).where(Notification.user_id == user.id)
    if unread_only:
        stmt = stmt.where(Notification.read_at.is_(None))
    items = db.scalars(stmt.order_by(Notification.id.desc()).limit(limit)).all()
    unread = db.execute(
        select(func.count()).where(Notification.user_id == user.id, Notification.read_at.is_(None))
    ).scalar_one()
    return {"unread": unread, "items": [NotificationOut.model_validate(n) for n in items]}


@router.post("/notifications/read", status_code=204)
def mark_read(db: DB, user: CurrentUser, ids: list[int] | None = Query(None)):
    stmt = update(Notification).where(
        Notification.user_id == user.id, Notification.read_at.is_(None)
    )
    if ids:
        stmt = stmt.where(Notification.id.in_(ids))
    db.execute(stmt.values(read_at=datetime.now(UTC)))
    db.commit()
