"""我的板块：个人资料、设置（单条数据权限开关 + 通知偏好）、消息提醒、删除记录。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session as DBSession

from .. import aggregates
from ..database import get_db
from ..models import Consent, Debate, DebateMessage, DebateParticipant, Message, Notification, SessionRecord, User
from ..routers.auth import user_payload
from ..routers.deps import require_user

router = APIRouter(prefix="/api/me", tags=["me"])

AGE_GROUPS = aggregates.AGE_GROUPS
GENDERS = aggregates.GENDERS


class ProfileIn(BaseModel):
    nickname: str | None = Field(default=None, max_length=20)
    age: int | None = None
    age_group: str | None = None
    gender: str | None = None
    bio: str | None = Field(default=None, max_length=200)


class SettingsIn(BaseModel):
    # 三项数据权限各自独立开关（默认关闭，按页面分别开启）
    allow_history: bool | None = None
    allow_weekly: bool | None = None
    allow_stats: bool | None = None
    notify_match: bool | None = None
    notify_turn: bool | None = None
    notify_topic: bool | None = None


class ReadIn(BaseModel):
    ids: list[int] = []
    all: bool = False


def _consents(db: DBSession, user_id: int) -> Consent:
    row = db.get(Consent, user_id)
    if row is None:
        row = Consent(user_id=user_id, allow_history=False, allow_weekly=False, allow_stats=False)
        db.add(row)
        db.flush()
    return row


def _settings_payload(db: DBSession, user: User) -> dict:
    row = _consents(db, user.id)
    return {
        "allow_history": row.allow_history,
        "allow_weekly": row.allow_weekly,
        "allow_stats": row.allow_stats,
        "notify_match": user.notify_match,
        "notify_turn": user.notify_turn,
        "notify_topic": user.notify_topic,
    }


def _apply_withdrawal(db: DBSession, user_id: int, row: Consent) -> dict:
    """关闭某项权限时立即清理对应数据（会话进行中的临时数据在结束时清理）。"""
    purged = {"messages": 0, "sessions": 0, "debate_messages": 0}
    sessions = (
        db.query(SessionRecord)
        .filter(SessionRecord.user_id == user_id, SessionRecord.finished_at.is_not(None))
        .all()
    )
    if not row.allow_history:
        for s in sessions:
            purged["messages"] += (
                db.query(Message)
                .filter(Message.session_id == s.id)
                .delete(synchronize_session=False)
            )
    if not row.allow_history and not row.allow_stats:
        for s in sessions:
            db.delete(s)
            purged["sessions"] += 1
    parts = (
        db.query(DebateParticipant)
        .filter(DebateParticipant.user_id == user_id, DebateParticipant.kind == "user")
        .all()
    )
    for p in parts:
        debate = db.get(Debate, p.debate_id)
        if debate is None:
            continue
        all_allow = True
        for other in (
            db.query(DebateParticipant)
            .filter(DebateParticipant.debate_id == debate.id, DebateParticipant.kind == "user")
            .all()
        ):
            c = db.get(Consent, other.user_id)
            if not (c and c.allow_history):
                all_allow = False
                break
        if not all_allow:
            purged["debate_messages"] += (
                db.query(DebateMessage)
                .filter(DebateMessage.debate_id == debate.id)
                .delete(synchronize_session=False)
            )
    db.commit()
    return purged


@router.get("/profile")
def get_profile(user: User = Depends(require_user)):
    return user_payload(user)


@router.patch("/profile")
def patch_profile(
    body: ProfileIn,
    db: DBSession = Depends(get_db),
    user: User = Depends(require_user),
):
    if body.nickname is not None:
        nickname = body.nickname.strip()
        if nickname:
            user.nickname = nickname[:20]
    if body.age is not None:
        if body.age and not (1 <= body.age <= 120):
            raise HTTPException(status_code=422, detail="年龄需在 1–120 之间")
        user.age = body.age or None
        user.age_group = aggregates.age_group_of(body.age) if body.age else ""
    if body.age_group is not None:
        if body.age_group and body.age_group not in AGE_GROUPS:
            raise HTTPException(status_code=422, detail=f"年龄段取值需为 {AGE_GROUPS} 之一或留空")
        user.age_group = body.age_group
    if body.gender is not None:
        if body.gender and body.gender not in GENDERS:
            raise HTTPException(status_code=422, detail=f"性别取值需为 {GENDERS} 之一或留空")
        user.gender = body.gender
    if body.bio is not None:
        user.bio = body.bio.strip()[:200]
    db.commit()
    return user_payload(user)


@router.get("/settings")
def get_settings(
    db: DBSession = Depends(get_db),
    user: User = Depends(require_user),
):
    return _settings_payload(db, user)


@router.patch("/settings")
def patch_settings(
    body: SettingsIn,
    db: DBSession = Depends(get_db),
    user: User = Depends(require_user),
):
    row = _consents(db, user.id)
    if body.allow_history is not None:
        row.allow_history = body.allow_history
    if body.allow_weekly is not None:
        row.allow_weekly = body.allow_weekly
    if body.allow_stats is not None:
        row.allow_stats = body.allow_stats
    if body.notify_match is not None:
        user.notify_match = body.notify_match
    if body.notify_turn is not None:
        user.notify_turn = body.notify_turn
    if body.notify_topic is not None:
        user.notify_topic = body.notify_topic
    db.commit()
    purged = _apply_withdrawal(db, user.id, row)
    return {"settings": _settings_payload(db, user), "purged": purged}


@router.get("/notifications")
def list_notifications(
    db: DBSession = Depends(get_db),
    user: User = Depends(require_user),
):
    rows = (
        db.query(Notification)
        .filter(Notification.user_id == user.id)
        .order_by(Notification.id.desc())
        .limit(50)
        .all()
    )
    return {
        "unread": _unread(db, user.id),
        "items": [
            {
                "id": n.id,
                "type": n.type,
                "title": n.title,
                "content": n.content,
                "ref_id": n.ref_id,
                "read": n.read,
                "created_at": n.created_at.isoformat(),
            }
            for n in rows
        ],
    }


def _unread(db: DBSession, user_id: int) -> int:
    from sqlalchemy import func

    return (
        db.query(func.count(Notification.id))
        .filter(Notification.user_id == user_id, Notification.read.is_(False))
        .scalar()
        or 0
    )


@router.post("/notifications/read")
def mark_read(
    body: ReadIn,
    db: DBSession = Depends(get_db),
    user: User = Depends(require_user),
):
    query = db.query(Notification).filter(Notification.user_id == user.id, Notification.read.is_(False))
    if body.all:
        query.update({"read": True}, synchronize_session=False)
    elif body.ids:
        query.filter(Notification.id.in_(body.ids)).update({"read": True}, synchronize_session=False)
    db.commit()
    return {"unread": _unread(db, user.id)}


@router.delete("/records")
def delete_all_records(
    db: DBSession = Depends(get_db),
    user: User = Depends(require_user),
):
    """无条件删除本人全部记录（无论权限状态如何）。"""
    counts = aggregates.purge_user_data(db, user.id)
    return {"deleted": counts}
