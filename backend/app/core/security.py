import hashlib
from datetime import UTC, datetime, timedelta

import jwt
from pwdlib import PasswordHash

from app.core.config import get_settings

_hasher = PasswordHash.recommended()


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    return _hasher.verify(password, password_hash)


def create_access_token(user_id: int, token_version: int) -> str:
    s = get_settings()
    now = datetime.now(UTC)
    payload = {
        "sub": str(user_id),
        "tv": token_version,  # bumped on password change / deactivation to revoke old tokens
        "iat": now,
        "exp": now + timedelta(minutes=s.access_token_minutes),
    }
    return jwt.encode(payload, s.jwt_secret, algorithm=s.jwt_algorithm)


def decode_access_token(token: str) -> dict:
    s = get_settings()
    return jwt.decode(token, s.jwt_secret, algorithms=[s.jwt_algorithm])


# Password-reset links. Signed with a key derived from (not equal to) the JWT secret and a
# distinct audience, so a reset token can never pass as an access token or vice versa. The
# token also carries a fingerprint of the current password hash: once the password changes,
# every earlier link stops working (single use).
_RESET_AUD = "apex-password-reset"


def _reset_key() -> str:
    return hashlib.sha256(f"{get_settings().jwt_secret}|password-reset".encode()).hexdigest()


def password_fingerprint(password_hash: str) -> str:
    return hashlib.sha256(password_hash.encode()).hexdigest()[:24]


def create_reset_token(user_id: int, password_hash: str) -> str:
    now = datetime.now(UTC)
    payload = {
        "sub": str(user_id),
        "fp": password_fingerprint(password_hash),
        "aud": _RESET_AUD,
        "iat": now,
        "exp": now + timedelta(minutes=get_settings().password_reset_minutes),
    }
    return jwt.encode(payload, _reset_key(), algorithm="HS256")


def decode_reset_token(token: str) -> dict:
    return jwt.decode(token, _reset_key(), algorithms=["HS256"], audience=_RESET_AUD)
