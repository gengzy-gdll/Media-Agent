"""注册 / 登录 / 登出 / 当前用户。

首位注册的用户自动成为管理员（课程演示场景：答辩组内指定一人先注册即可）。
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session as DBSession

from .. import auth as authsvc
from ..database import get_db
from ..models import Consent, ReviewLog, User, utcnow
from ..notify import unread_count
from ..routers.deps import require_user

router = APIRouter(prefix="/api/auth", tags=["auth"])


class RegisterIn(BaseModel):
    username: str
    password: str = Field(min_length=1, max_length=64)
    nickname: str = Field(default="", max_length=20)


class LoginIn(BaseModel):
    username: str
    password: str


def user_payload(user: User, db: DBSession | None = None) -> dict:
    data = {
        "id": user.id,
        "username": user.username,
        "nickname": user.nickname or user.username,
        "age": user.age,
        "age_group": user.age_group,
        "gender": user.gender,
        "bio": user.bio,
        "is_admin": user.is_admin,
        "notify_match": user.notify_match,
        "notify_turn": user.notify_turn,
        "notify_topic": user.notify_topic,
        "created_at": user.created_at.isoformat(),
    }
    if db is not None:
        data["unread_notifications"] = unread_count(db, user.id)
    return data


@router.post("/register", status_code=201)
def register(body: RegisterIn, db: DBSession = Depends(get_db)):
    username = body.username.strip()
    err = authsvc.validate_username(username)
    if err:
        raise HTTPException(status_code=422, detail=err)
    err = authsvc.validate_password(body.password)
    if err:
        raise HTTPException(status_code=422, detail=err)
    if db.query(User).filter(User.username == username).first() is not None:
        raise HTTPException(status_code=409, detail="用户名已存在")

    first_user = db.query(User).count() == 0
    salt = authsvc.new_salt()
    user = User(
        username=username,
        password_hash=authsvc.hash_password(body.password, salt),
        salt=salt,
        nickname=(body.nickname or username)[:20],
        is_admin=first_user,
    )
    db.add(user)
    db.flush()
    # 数据权限默认关闭（用户点进对应页面时分别同意开启）
    db.add(
        Consent(
            user_id=user.id,
            allow_history=False,
            allow_weekly=False,
            allow_stats=False,
        )
    )
    if first_user:
        db.add(
            ReviewLog(
                topic_id="system",
                action="admin_init",
                reviewer=username,
                note="首位注册用户，自动授予管理员",
            )
        )
    db.commit()
    db.refresh(user)
    token = authsvc.issue_token(db, user.id)
    return {"token": token, "user": user_payload(user, db), "is_first_admin": first_user}


@router.post("/login")
def login(body: LoginIn, db: DBSession = Depends(get_db)):
    user = db.query(User).filter(User.username == body.username.strip()).first()
    if user is None or not authsvc.verify_password(body.password, user.salt, user.password_hash):
        raise HTTPException(status_code=401, detail="用户名或密码错误")
    user.last_login_at = utcnow()
    db.commit()
    token = authsvc.issue_token(db, user.id)
    return {"token": token, "user": user_payload(user, db)}


@router.post("/logout")
def logout(
    x_auth_token: str = Header(default=""),
    db: DBSession = Depends(get_db),
):
    from ..auth import user_from_token

    user = user_from_token(db, x_auth_token.strip())
    if user is not None:
        authsvc.revoke_token(db, x_auth_token.strip())
    return {"ok": True}


@router.get("/me")
def whoami(user: User = Depends(require_user), db: DBSession = Depends(get_db)):
    return user_payload(user, db)
