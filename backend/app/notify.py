"""站内通知（按用户偏好投递）。"""

from __future__ import annotations

from sqlalchemy.orm import Session as DBSession

from .models import Notification, User

TYPE_TITLES = {
    "match": "辩论已匹配",
    "turn": "轮到你发言",
    "topic": "新议题上线",
    "debate_end": "辩论已结束",
}


def notify(db: DBSession, user_id: int, ntype: str, content: str, ref_id: str = "", user: User | None = None) -> bool:
    """写一条通知；返回是否实际写入（用户关闭了对应提醒则不写）。"""
    if user is None:
        user = db.get(User, user_id)
    if user is None:
        return False
    pref = {
        "match": user.notify_match,
        "turn": user.notify_turn,
        "topic": user.notify_topic,
        "debate_end": True,  # 辩论结束不设偏好，始终提醒
    }.get(ntype, True)
    if not pref:
        return False
    db.add(
        Notification(
            user_id=user_id,
            type=ntype,
            title=TYPE_TITLES.get(ntype, "提醒"),
            content=content[:300],
            ref_id=ref_id[:80],
        )
    )
    return True


def unread_count(db: DBSession, user_id: int) -> int:
    from sqlalchemy import func

    return (
        db.query(func.count(Notification.id))
        .filter(Notification.user_id == user_id, Notification.read.is_(False))
        .scalar()
        or 0
    )
