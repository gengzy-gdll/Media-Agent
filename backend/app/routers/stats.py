"""数据统计栏目接口：群体分布（可按年龄段分组）、个人画像、周报、判断与辩论全量历史。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session as DBSession

from .. import aggregates, config
from ..database import get_db
from ..models import Consent, Debate, DebateParticipant, Topic, User
from ..routers.deps import optional_user, require_user

router = APIRouter(prefix="/api/stats", tags=["stats"])


def _topic_or_404(db: DBSession, topic_id: str) -> Topic:
    topic = db.get(Topic, topic_id)
    if topic is None:
        raise HTTPException(status_code=404, detail="议题不存在")
    return topic


@router.get("/topics/{topic_id}")
def topic_stats(
    topic_id: str,
    group_by: str | None = Query(default=None),
    db: DBSession = Depends(get_db),
    user: User | None = Depends(optional_user),
):
    """群体统计：浏览可看总体计数；登录后可请求年龄段分组（受样本门槛约束）。"""
    topic = _topic_or_404(db, topic_id)
    if group_by and group_by not in ("age_group", "gender"):
        raise HTTPException(status_code=422, detail="group_by 仅支持 age_group 或 gender")
    if group_by and user is None:
        raise HTTPException(status_code=401, detail="分组统计需登录后查看")
    dist = aggregates.topic_distribution(db, topic_id, group_by=group_by)
    dist["options"] = topic.options
    overall = dist["overall"]
    dist["overall"]["hint"] = (
        None
        if overall["threshold_met"]
        else f"样本少于 {config.STAT_MIN_SAMPLE} 人，暂不展示人数与百分比，避免反推个体"
    )
    for g in dist.get("groups", []):
        g["hint"] = (
            None
            if g["threshold_met"]
            else f"该分组样本不足 {config.STAT_MIN_SAMPLE} 人，暂不展示人数与百分比"
        )
    return dist


@router.get("/me")
def my_stats(
    db: DBSession = Depends(get_db),
    user: User = Depends(require_user),
):
    """数据统计栏目“我的视角”：画像、周报、判断历史、辩论详细历史、我分享的观点。"""
    consents = db.get(Consent, user.id)
    allow_weekly = bool(consents and consents.allow_weekly)
    allow_history = bool(consents and consents.allow_history)
    allow_stats = bool(consents and consents.allow_stats)

    profile = aggregates.personal_profile(db, user.id)
    weekly = aggregates.weekly_report(db, user.id) if allow_weekly else None
    sessions = aggregates.my_sessions_history(db, user.id)
    debates = aggregates.my_debates_history(db, user.id, include_messages=True)
    opinions = aggregates.my_opinions(db, user.id)

    note = None
    if not (allow_history or allow_stats):
        note = "你已关闭历史与统计权限，判断记录已被清除；重新开启后将重新积累。"
    elif not allow_history:
        note = "历史文本权限已关闭：仅保留判断记录（不含对话文本）。"
    detail = {p: aggregates.detail_stats(db, user.id, p) for p in ("week", "month", "all")}
    return {
        "profile": profile,
        "detail": detail,
        "weekly": weekly,
        "weekly_note": None if allow_weekly else "开启数据权限后可生成周报，可在「我的-设置」开启",
        "sessions": sessions,
        "debates": debates,
        "opinions": opinions,
        "note": note,
    }
