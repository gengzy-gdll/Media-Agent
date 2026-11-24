"""议题路由：列表 / 详情 / 观点墙。浏览无需登录；分享观点需登录。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session as DBSession

from .. import guardrails
from ..aggregates import consented_session_ids, topic_opinions
from ..database import get_db
from ..models import Consent, Opinion, SessionRecord, Source, Topic
from ..models import User
from ..routers.deps import optional_user, require_user
from ..serializers import topic_card, topic_payload

router = APIRouter(prefix="/api/topics", tags=["topics"])


def _get_published(db: DBSession, topic_id: str) -> Topic:
    topic = db.get(Topic, topic_id)
    if topic is None or topic.status == "draft":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="议题不存在")
    if topic.status == "offline":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="该议题已下线（发现错误后暂停使用），你可以删除自己的记录",
        )
    return topic


@router.get("")
def list_topics(
    domain: str | None = Query(default=None),
    db: DBSession = Depends(get_db),
    user: User | None = Depends(optional_user),
):
    query = db.query(Topic).filter(Topic.status == "published")
    if domain:
        query = query.filter(Topic.domain == domain)
    topics = query.order_by(Topic.updated_at.desc()).all()
    consented = set(consented_session_ids(db))
    counts: dict[str, int] = {}
    if consented:
        rows = (
            db.query(SessionRecord.topic_id)
            .filter(SessionRecord.finished_at.is_not(None), SessionRecord.id.in_(consented))
            .all()
        )
        for (tid,) in rows:
            counts[tid] = counts.get(tid, 0) + 1
    # 登录用户标记自己是否已参与
    mine: set[str] = set()
    if user is not None:
        mine = {
            tid
            for (tid,) in db.query(SessionRecord.topic_id)
            .filter(SessionRecord.user_id == user.id, SessionRecord.finished_at.is_not(None))
            .all()
        }
    return [topic_card(t, counts.get(t.id, 0), participated=t.id in mine if user else None) for t in topics]


@router.get("/{topic_id}")
def get_topic(topic_id: str, db: DBSession = Depends(get_db)):
    topic = _get_published(db, topic_id)
    sources = db.query(Source).filter(Source.topic_id == topic.id).all()
    return topic_payload(topic, sources)


@router.get("/{topic_id}/opinions")
def list_opinions(topic_id: str, db: DBSession = Depends(get_db)):
    _get_published(db, topic_id)
    return topic_opinions(db, topic_id)


class OpinionIn(BaseModel):
    content: str = Field(min_length=1, max_length=200)


@router.post("/{topic_id}/opinions", status_code=201)
def share_opinion(
    topic_id: str,
    body: OpinionIn,
    db: DBSession = Depends(get_db),
    user: User = Depends(require_user),
):
    """用户自愿把核心观点分享到观点墙（展示昵称，不展示账号）。"""
    topic = _get_published(db, topic_id)
    consent = db.get(Consent, user.id)
    if not (consent and consent.allow_stats):
        raise HTTPException(status_code=422, detail="未开启数据权限，观点无法加入群体画像；可在「我的-设置」开启")
    try:
        content = guardrails.sanitize_user_input(body.content, max_chars=200)
    except guardrails.InputViolation as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    ok, _reason = guardrails.check_agent_output(content, 200)
    if not ok:
        raise HTTPException(status_code=422, detail="内容未通过发布检查，请修改后重试")
    opinion = Opinion(
        topic_id=topic.id,
        user_id=user.id,
        content=content,
    )
    db.add(opinion)
    db.commit()
    db.refresh(opinion)
    return {
        "id": opinion.id,
        "content": opinion.content,
        "likes": opinion.likes,
        "author_nickname": user.nickname or user.username,
    }


@router.post("/opinions/{opinion_id}/like")
def like_opinion(opinion_id: int, db: DBSession = Depends(get_db)):
    opinion = db.get(Opinion, opinion_id)
    if opinion is None or opinion.status != "visible":
        raise HTTPException(status_code=404, detail="观点不存在")
    opinion.likes += 1
    db.commit()
    return {"id": opinion.id, "likes": opinion.likes}
