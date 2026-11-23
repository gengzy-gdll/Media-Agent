"""认证服务：密码散列（PBKDF2，标准库）与令牌签发。"""

from __future__ import annotations

import hashlib
import secrets
from datetime import timedelta

from sqlalchemy.orm import Session as DBSession

from .models import AuthToken, User, utcnow

TOKEN_DAYS = 30
PBKDF2_ITERATIONS = 200_000


def hash_password(password: str, salt: str) -> str:
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), PBKDF2_ITERATIONS)
    return digest.hex()


def verify_password(password: str, salt: str, password_hash: str) -> bool:
    return secrets.compare_digest(hash_password(password, salt), password_hash)


def new_salt() -> str:
    return secrets.token_hex(16)


def issue_token(db: DBSession, user_id: int) -> str:
    token = secrets.token_hex(32)
    db.add(
        AuthToken(
            token=token,
            user_id=user_id,
            expires_at=utcnow() + timedelta(days=TOKEN_DAYS),
        )
    )
    db.commit()
    return token


def revoke_token(db: DBSession, token: str) -> None:
    db.query(AuthToken).filter(AuthToken.token == token).delete(synchronize_session=False)
    db.commit()


def prune_expired_tokens(db: DBSession) -> int:
    return (
        db.query(AuthToken)
        .filter(AuthToken.expires_at < utcnow())
        .delete(synchronize_session=False)
    )


def user_from_token(db: DBSession, token: str) -> User | None:
    if not token:
        return None
    row = (
        db.query(AuthToken)
        .filter(AuthToken.token == token, AuthToken.expires_at > utcnow())
        .first()
    )
    if row is None:
        return None
    return db.get(User, row.user_id)


def validate_username(username: str) -> str | None:
    """返回错误信息；合法返回 None。"""
    if not (3 <= len(username) <= 20):
        return "用户名长度需在 3–20 个字符之间"
    allowed = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_")
    if not all(c in allowed for c in username):
        return "用户名只能包含字母、数字和下划线"
    return None


def validate_password(password: str) -> str | None:
    if len(password) < 6:
        return "密码至少 6 位"
    if len(password) > 64:
        return "密码过长"
    return None
