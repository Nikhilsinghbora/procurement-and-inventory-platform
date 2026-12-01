import logging
from datetime import UTC, datetime, timedelta

import jwt
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import Conflict, DomainError, NotFound
from app.core.rbac import R
from app.core.security import (
    create_reset_token,
    decode_reset_token,
    hash_password,
    password_fingerprint,
    verify_password,
)
from app.models import AuditLog, Permission, Role, User
from app.services import audit, messaging

log = logging.getLogger(__name__)

USER_FIELDS = ["email", "full_name", "employee_code", "is_active", "role_codes"]
MIN_PASSWORD = 10


def _check_password(pw: str) -> None:
    if len(pw) < MIN_PASSWORD:
        raise DomainError("weak_password", f"Password must be at least {MIN_PASSWORD} characters")


def _roles(db: Session, codes: list[str]) -> list[Role]:
    roles = list(db.scalars(select(Role).where(Role.code.in_(codes))))
    unknown = set(codes) - {r.code for r in roles}
    if unknown:
        raise DomainError("unknown_role", f"Unknown roles: {sorted(unknown)}")
    return roles


def get_by_email(db: Session, email: str) -> User | None:
    return db.execute(
        select(User).where(func.lower(User.email) == email.strip().lower())
    ).scalar_one_or_none()


def authenticate(db: Session, email: str, password: str) -> User | None:
    user = get_by_email(db, email)
    if user is None or not user.is_active or not verify_password(password, user.password_hash):
        return None
    user.last_login_at = datetime.now(UTC)
    audit.record(db, actor=user, action="auth.login", entity_type="user", entity_id=user.id)
    db.commit()
    return user


def create(
    db: Session,
    *,
    actor: User | None,
    email: str,
    full_name: str,
    password: str,
    role_codes: list[str],
    employee_code: str | None = None,
    must_change_password: bool = False,
) -> User:
    _check_password(password)
    if get_by_email(db, email) is not None:
        raise Conflict("email_exists", "A user with this email already exists")
    if (
        employee_code
        and db.execute(select(User).where(User.employee_code == employee_code)).scalar_one_or_none()
    ):
        raise Conflict("employee_code_exists", "Employee code already in use")
    user = User(
        email=email.strip(),
        full_name=full_name.strip(),
        employee_code=employee_code,
        password_hash=hash_password(password),
        must_change_password=must_change_password,
        roles=_roles(db, role_codes),
    )
    db.add(user)
    db.flush()
    audit.record(
        db,
        actor=actor,
        action="user.create",
        entity_type="user",
        entity_id=user.id,
        after=audit.snapshot(user, USER_FIELDS),
    )
    db.commit()
    return user


def update(
    db: Session,
    *,
    actor: User,
    user_id: int,
    full_name: str | None = None,
    is_active: bool | None = None,
    role_codes: list[str] | None = None,
    reason: str | None = None,
) -> User:
    user = db.get(User, user_id)
    if user is None:
        raise NotFound("user_not_found", "User not found")
    before = audit.snapshot(user, USER_FIELDS)
    if user.id == actor.id and (
        is_active is False
        or (
            role_codes is not None
            and R.SYSTEM_ADMIN.value not in role_codes
            and R.SYSTEM_ADMIN.value in user.role_codes
        )
    ):
        raise DomainError(
            "self_lockout", "You cannot deactivate yourself or remove your own admin role"
        )
    if full_name is not None:
        user.full_name = full_name.strip()
    if role_codes is not None:
        user.roles = _roles(db, role_codes)
    if is_active is not None and is_active != user.is_active:
        user.is_active = is_active
        if not is_active:
            user.token_version += 1  # revoke outstanding tokens
    db.flush()
    _ensure_an_admin_remains(db)
    audit.record(
        db,
        actor=actor,
        action="user.update",
        entity_type="user",
        entity_id=user.id,
        before=before,
        after=audit.snapshot(user, USER_FIELDS),
        reason=reason,
    )
    db.commit()
    return user


def _ensure_an_admin_remains(db: Session) -> None:
    n = db.execute(
        select(func.count(User.id))
        .join(User.roles)
        .where(Role.code == R.SYSTEM_ADMIN.value, User.is_active.is_(True))
    ).scalar_one()
    if n == 0:
        raise DomainError("last_admin", "At least one active System Administrator is required")


def reset_password(db: Session, *, actor: User, user_id: int, new_password: str) -> None:
    _check_password(new_password)
    user = db.get(User, user_id)
    if user is None:
        raise NotFound("user_not_found", "User not found")
    user.password_hash = hash_password(new_password)
    user.token_version += 1
    user.must_change_password = True  # the admin knows it, so it is only temporary
    audit.record(
        db, actor=actor, action="user.reset_password", entity_type="user", entity_id=user.id
    )
    db.commit()


def change_own_password(db: Session, *, user: User, current: str, new: str) -> None:
    if not verify_password(current, user.password_hash):
        raise DomainError("wrong_password", "Current password is incorrect")
    _check_password(new)
    if verify_password(new, user.password_hash):
        raise DomainError("same_password", "Choose a password different from the current one")
    user.password_hash = hash_password(new)
    user.token_version += 1
    user.must_change_password = False
    audit.record(
        db, actor=user, action="user.change_password", entity_type="user", entity_id=user.id
    )
    db.commit()


RESET_REQUEST_COOLDOWN = timedelta(minutes=2)


def request_password_reset(db: Session, email: str) -> None:
    """Email a reset link if the address belongs to an active user. Says nothing either way,
    so the endpoint can't be used to find out who has an account."""
    user = get_by_email(db, email)
    if user is None or not user.is_active:
        return
    recent = db.execute(
        select(AuditLog.id).where(
            AuditLog.action == "auth.password_reset_requested",
            AuditLog.entity_type == "user",
            AuditLog.entity_id == str(user.id),
            AuditLog.occurred_at > datetime.now(UTC) - RESET_REQUEST_COOLDOWN,
        )
    ).first()
    if recent:  # one email per cooldown window: no mailbox flooding
        return
    s = get_settings()
    token = create_reset_token(user.id, user.password_hash)
    link = f"{s.frontend_url.rstrip('/')}/reset-password?token={token}"
    body = (
        f"Hello {user.full_name},\n\n"
        "Someone (hopefully you) asked to reset the password for your Apex account.\n"
        f"Choose a new password here within {s.password_reset_minutes} minutes:\n\n{link}\n\n"
        "If you didn't ask for this, ignore this email; your password stays the same.\n"
    )
    audit.record(
        db,
        actor=None,
        action="auth.password_reset_requested",
        entity_type="user",
        entity_id=user.id,
    )
    db.commit()
    try:
        messaging.send_email(user.email, "Reset your Apex password", body)
    except messaging.SendError:
        log.exception("password reset email to user %s failed", user.id)
        return
    if s.email_backend == "log" and s.environment != "production":
        log.info("password reset link for %s (dev only): %s", user.email, link)


def reset_password_with_token(db: Session, token: str, new: str) -> None:
    invalid = DomainError("invalid_reset_link", "This reset link is invalid or has expired")
    try:
        payload = decode_reset_token(token)
        user = db.get(User, int(payload["sub"]))
    except (jwt.PyJWTError, KeyError, ValueError):
        raise invalid from None
    if (
        user is None
        or not user.is_active
        or payload.get("fp") != password_fingerprint(user.password_hash)
    ):
        raise invalid
    _check_password(new)
    user.password_hash = hash_password(new)
    user.token_version += 1  # signs out every existing session
    user.must_change_password = False
    audit.record(
        db, actor=user, action="auth.password_reset", entity_type="user", entity_id=user.id
    )
    db.commit()


def set_role_permissions(
    db: Session, *, actor: User, role_code: str, permission_codes: list[str], reason: str | None
) -> Role:
    if not reason or not reason.strip():
        raise DomainError("reason_required", "A reason is required to change role permissions")
    role = db.execute(select(Role).where(Role.code == role_code)).scalar_one_or_none()
    if role is None:
        raise NotFound("role_not_found", "Role not found")
    if role.code == R.SYSTEM_ADMIN.value:
        raise DomainError("protected_role", "System Administrator permissions cannot be reduced")
    perms = list(db.scalars(select(Permission).where(Permission.code.in_(permission_codes))))
    unknown = set(permission_codes) - {p.code for p in perms}
    if unknown:
        raise DomainError("unknown_permission", f"Unknown permissions: {sorted(unknown)}")
    before = sorted(p.code for p in role.permissions)
    role.permissions = perms
    audit.record(
        db,
        actor=actor,
        action="role.set_permissions",
        entity_type="role",
        entity_id=role.code,
        before={"permissions": before},
        after={"permissions": sorted(permission_codes)},
        reason=reason.strip(),
    )
    db.commit()
    return role
