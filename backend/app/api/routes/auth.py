from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import OAuth2PasswordRequestForm

from app.api.deps import DB, CurrentUser
from app.core.security import create_access_token
from app.schemas import (
    ForgotPassword,
    MeOut,
    PasswordChange,
    PasswordResetWithToken,
    TokenOut,
    UserOut,
)
from app.services import users as user_svc

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/login", response_model=TokenOut)
def login(db: DB, form: Annotated[OAuth2PasswordRequestForm, Depends()]):
    user = user_svc.authenticate(db, form.username, form.password)
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Incorrect email or password")
    return TokenOut(access_token=create_access_token(user.id, user.token_version))


@router.get("/me", response_model=MeOut)
def me(user: CurrentUser):
    base = UserOut.model_validate(user).model_dump()
    return MeOut(**base, permissions=sorted(user.permission_codes))


@router.post("/change-password", status_code=204)
def change_password(db: DB, user: CurrentUser, body: PasswordChange):
    user_svc.change_own_password(
        db, user=user, current=body.current_password, new=body.new_password
    )


@router.post("/forgot-password", status_code=202)
def forgot_password(db: DB, body: ForgotPassword):
    """Always 202, whether or not the email has an account."""
    user_svc.request_password_reset(db, body.email)
    return {"detail": "If that email has an Apex account, a reset link is on its way."}


@router.post("/reset-password", status_code=204)
def reset_password(db: DB, body: PasswordResetWithToken):
    user_svc.reset_password_with_token(db, body.token, body.new_password)
