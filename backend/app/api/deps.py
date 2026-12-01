from collections.abc import Callable
from typing import Annotated

import jwt
from fastapi import Depends, Header, HTTPException, Request, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.rbac import P
from app.core.security import decode_access_token
from app.models import User

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/login")

DB = Annotated[Session, Depends(get_db)]


# While an admin-set (temporary) password is in use, only these endpoints answer.
PASSWORD_CHANGE_ALLOWED = {"/api/v1/auth/me", "/api/v1/auth/change-password"}


def get_current_user(
    request: Request, db: DB, token: Annotated[str, Depends(oauth2_scheme)]
) -> User:
    unauthorized = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or expired credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        payload = decode_access_token(token)
        user_id = int(payload["sub"])
        token_version = int(payload["tv"])
    except (jwt.PyJWTError, KeyError, ValueError):
        raise unauthorized from None
    user = db.get(User, user_id)
    if user is None or not user.is_active or user.token_version != token_version:
        raise unauthorized
    if user.must_change_password and request.url.path not in PASSWORD_CHANGE_ALLOWED:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            {"code": "password_change_required", "message": "Choose a new password to continue"},
        )
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


def require(*permissions: P) -> Callable[..., User]:
    """Dependency factory: the caller must hold *all* listed permissions."""

    def checker(user: CurrentUser) -> User:
        missing = [p.value for p in permissions if p.value not in user.permission_codes]
        if missing:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={"code": "permission_denied", "missing": missing},
            )
        return user

    return checker


IdempotencyKey = Annotated[str | None, Header(alias="Idempotency-Key", max_length=100)]
