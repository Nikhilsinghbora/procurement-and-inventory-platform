from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select

from app.api.deps import DB, require
from app.core.rbac import P
from app.models import Permission, Role, User
from app.schemas import (
    Page,
    PasswordReset,
    PermissionOut,
    RoleOut,
    RolePermissionsIn,
    UserCreate,
    UserOut,
    UserUpdate,
)
from app.services import users as user_svc

router = APIRouter(tags=["users & roles"])


@router.get("/users", response_model=Page[UserOut])
def list_users(
    db: DB,
    _: Annotated[User, Depends(require(P.USERS_READ))],
    q: str | None = None,
    limit: int = Query(50, le=200),
    offset: int = 0,
):
    stmt = select(User)
    if q:
        like = f"%{q.lower()}%"
        stmt = stmt.where(func.lower(User.full_name).like(like) | func.lower(User.email).like(like))
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
    items = db.scalars(stmt.order_by(User.full_name).limit(limit).offset(offset)).all()
    return Page(items=items, total=total, limit=limit, offset=offset)


@router.post("/users", response_model=UserOut, status_code=201)
def create_user(db: DB, actor: Annotated[User, Depends(require(P.USERS_MANAGE))], body: UserCreate):
    return user_svc.create(
        db,
        actor=actor,
        email=body.email,
        full_name=body.full_name,
        password=body.password,
        role_codes=body.role_codes,
        employee_code=body.employee_code,
        must_change_password=True,  # the admin chose it: the user replaces it at first sign-in
    )


@router.patch("/users/{user_id}", response_model=UserOut)
def update_user(
    db: DB, actor: Annotated[User, Depends(require(P.USERS_MANAGE))], user_id: int, body: UserUpdate
):
    return user_svc.update(
        db,
        actor=actor,
        user_id=user_id,
        full_name=body.full_name,
        is_active=body.is_active,
        role_codes=body.role_codes,
        reason=body.reason,
    )


@router.post("/users/{user_id}/reset-password", status_code=204)
def reset_password(
    db: DB,
    actor: Annotated[User, Depends(require(P.USERS_MANAGE))],
    user_id: int,
    body: PasswordReset,
):
    user_svc.reset_password(db, actor=actor, user_id=user_id, new_password=body.new_password)


@router.get("/roles", response_model=list[RoleOut])
def list_roles(db: DB, _: Annotated[User, Depends(require(P.USERS_READ))]):
    return db.scalars(select(Role).order_by(Role.id)).all()


@router.get("/permissions", response_model=list[PermissionOut])
def list_permissions(db: DB, _: Annotated[User, Depends(require(P.USERS_READ))]):
    return db.scalars(select(Permission).order_by(Permission.code)).all()


@router.put("/roles/{role_code}/permissions", response_model=RoleOut)
def set_role_permissions(
    db: DB,
    actor: Annotated[User, Depends(require(P.ROLES_MANAGE))],
    role_code: str,
    body: RolePermissionsIn,
):
    return user_svc.set_role_permissions(
        db,
        actor=actor,
        role_code=role_code,
        permission_codes=body.permission_codes,
        reason=body.reason,
    )
