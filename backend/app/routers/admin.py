"""管理端（仅管理员账户）：议题人工审核（发布/下线）、草稿创建、审核日志、观点墙治理。

责任维度（docs/ETHICS.md）：议题上线前人工审核；发现错误可下线、修复、复测并记录版本。
发布新议题时向开启提醒的用户推送站内通知。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session as DBSession

from .. import notify
from ..database import get_db
from ..models import Opinion, ReviewLog, Source, Topic, User
from ..routers.deps import require_admin_user
from ..topic_loader import TopicValidationError, validate_topic_dict

router = APIRouter(prefix="/api/admin", tags=["admin"])


class TopicAction(BaseModel):
    reviewer: str = Field(min_length=1, max_length=100)
    note: str = Field(default="", max_length=500)


class OfflineIn(BaseModel):
    reviewer: str = Field(min_length=1, max_length=100)
    reason: str = Field(min_length=1, max_length=500)


def _log(db: DBSession, topic_id: str, action: str, reviewer: str, note: str) -> None:
    db.add(ReviewLog(topic_id=topic_id, action=action, reviewer=reviewer, note=note))


@router.get("/topics")
def list_all_topics(
    db: DBSession = Depends(get_db),
    _admin: User = Depends(require_admin_user),
):
    topics = db.query(Topic).order_by(Topic.updated_at.desc()).all()
    return [
        {
            "id": t.id,
            "title": t.title,
            "domain": t.domain,
            "status": t.status,
            "version": t.version,
            "reviewer": t.reviewer,
            "review_note": t.review_note,
            "offline_reason": t.offline_reason,
            "summary": t.summary,
        }
        for t in topics
    ]


@router.post("/topics", status_code=201)
def create_draft_topic(
    body: dict,
    db: DBSession = Depends(get_db),
    _admin: User = Depends(require_admin_user),
):
    try:
        data = validate_topic_dict(body)
    except TopicValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if db.get(Topic, data["id"]) is not None:
        raise HTTPException(status_code=409, detail="议题 id 已存在")
    data["status"] = "draft"  # 新议题一律从 draft 开始，必须经人工审核发布
    topic = Topic(
        id=data["id"],
        title=data["title"],
        domain=data["domain"],
        summary=data["summary"],
        epigraph=data.get("epigraph", ""),
        context=data["context"],
        facts=data["facts"],
        opinions=data["opinions"],
        hypotheses=data["hypotheses"],
        stakeholders=data["stakeholders"],
        options=data["options"],
        stance_opposites=data["stance_opposites"],
        challenge_script=data["challenge_script"],
        related_topic_ids=data["related_topic_ids"],
        status=data["status"],
        version=data["version"],
    )
    db.add(topic)
    for s in data["sources"]:
        db.add(
            Source(
                id=f"{data['id']}::{s['id']}",
                topic_id=data["id"],
                title=s["title"],
                url=s["url"],
                source_type=s["source_type"],
                verified=s["verified"],
                checked_at=s["checked_at"],
                note=s["note"],
            )
        )
    _log(db, data["id"], "create", "system", "管理端创建草稿")
    db.commit()
    return {"id": topic.id, "status": topic.status}


@router.post("/topics/{topic_id}/publish")
def publish_topic(
    topic_id: str,
    body: TopicAction,
    db: DBSession = Depends(get_db),
    admin: User = Depends(require_admin_user),
):
    topic = db.get(Topic, topic_id)
    if topic is None:
        raise HTTPException(status_code=404, detail="议题不存在")
    was_draft = topic.status != "published"
    topic.status = "published"
    topic.reviewer = body.reviewer
    topic.review_note = body.note
    topic.offline_reason = ""
    _log(db, topic.id, "publish", body.reviewer, body.note)
    # 新议题上线 → 通知开启提醒的用户
    if was_draft:
        for u in db.query(User).all():
            notify.notify(db, u.id, "topic", f"新议题上线：「{topic.title}」", topic.id, user=u)
    db.commit()
    return {"id": topic.id, "status": topic.status, "reviewer": topic.reviewer}


@router.post("/topics/{topic_id}/offline")
def offline_topic(
    topic_id: str,
    body: OfflineIn,
    db: DBSession = Depends(get_db),
    _admin: User = Depends(require_admin_user),
):
    """下线议题：终止新会话与辩论，保留已授权用户的删除入口。"""
    topic = db.get(Topic, topic_id)
    if topic is None:
        raise HTTPException(status_code=404, detail="议题不存在")
    topic.status = "offline"
    topic.offline_reason = body.reason
    _log(db, topic.id, "offline", body.reviewer, body.reason)
    db.commit()
    return {"id": topic.id, "status": topic.status, "reason": body.reason}


@router.post("/opinions/{opinion_id}/hide")
def hide_opinion(
    opinion_id: int,
    body: TopicAction,
    db: DBSession = Depends(get_db),
    _admin: User = Depends(require_admin_user),
):
    opinion = db.get(Opinion, opinion_id)
    if opinion is None:
        raise HTTPException(status_code=404, detail="观点不存在")
    opinion.status = "hidden"
    _log(db, opinion.topic_id, "hide_opinion", body.reviewer, body.note or f"隐藏观点 #{opinion.id}")
    db.commit()
    return {"id": opinion.id, "status": opinion.status}


@router.get("/review-logs")
def review_logs(
    db: DBSession = Depends(get_db),
    _admin: User = Depends(require_admin_user),
):
    logs = db.query(ReviewLog).order_by(ReviewLog.id.desc()).limit(100).all()
    return [
        {
            "id": log.id,
            "topic_id": log.topic_id,
            "action": log.action,
            "reviewer": log.reviewer,
            "note": log.note,
            "created_at": log.created_at.isoformat(),
        }
        for log in logs
    ]


@router.get("/users")
def list_users(
    db: DBSession = Depends(get_db),
    _admin: User = Depends(require_admin_user),
):
    """管理员可查看用户名与注册时间（不含密码与联系方式）。"""
    users = db.query(User).order_by(User.id.asc()).all()
    return [
        {
            "id": u.id,
            "username": u.username,
            "nickname": u.nickname or u.username,
            "age_group": u.age_group,
            "is_admin": u.is_admin,
            "created_at": u.created_at.isoformat(),
        }
        for u in users
    ]
