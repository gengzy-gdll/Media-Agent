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
from ..serializers import source_payload
from ..routers.deps import require_admin_user
from ..topic_loader import (
    TopicValidationError,
    legacy_claims_from_fields,
    legacy_projections,
    validate_topic_dict,
)

router = APIRouter(prefix="/api/admin", tags=["admin"])


class TopicAction(BaseModel):
    reviewer: str = Field(min_length=1, max_length=100)
    note: str = Field(default="", max_length=500)
    # 发布时人工逐条确认的事实 claim；这是 claims[].verification 变为 verified 的唯一入口
    verified_claim_ids: list[str] = Field(default_factory=list)


class OfflineIn(BaseModel):
    reviewer: str = Field(min_length=1, max_length=100)
    reason: str = Field(min_length=1, max_length=500)


def _log(db: DBSession, topic_id: str, action: str, reviewer: str, note: str) -> None:
    db.add(ReviewLog(topic_id=topic_id, action=action, reviewer=reviewer, note=note))


def _topic_fields(data: dict) -> dict:
    """内容字段的唯一映射处：创建与修改共用，避免两处漂移。"""
    return {
        "title": data["title"],
        "domain": data["domain"],
        "summary": data["summary"],
        "epigraph": data.get("epigraph", ""),
        "context": data["context"],
        "judgment_prompt": data["judgment_prompt"],
        "claims": data["claims"],
        "challenge_groups": data["challenge_groups"],
        "stakeholders": data["stakeholders"],
        "options": data["options"],
        "stance_opposites": data["stance_opposites"],
        "consideration_dimensions": data["consideration_dimensions"],
        "feedback_note": data["feedback_note"],
        "related_reading": data["related_reading"],
        "related_topic_ids": data["related_topic_ids"],
    }


def _source_row(topic_id: str, s: dict) -> Source:
    return Source(
        id=f"{topic_id}::{s['id']}",
        topic_id=topic_id,
        title=s["title"],
        url=s["url"],
        source_type=s["source_type"],
        publisher=s["publisher"],
        published_at=s["published_at"],
        language=s["language"],
        checked_at=s["checked_at"],
        note=s["note"],
    )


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
        status=data["status"],
        version=data["version"],
        **_topic_fields(data),
    )
    db.add(topic)
    for s in data["sources"]:
        db.add(_source_row(data["id"], s))
    _log(db, data["id"], "create", "system", "管理端创建草稿")
    db.commit()
    return {"id": topic.id, "status": topic.status}


@router.get("/topics/{topic_id}")
def get_topic_detail(
    topic_id: str,
    db: DBSession = Depends(get_db),
    _admin: User = Depends(require_admin_user),
):
    """管理员读取议题完整内容（任意状态），供编辑表单预填。"""
    t = db.get(Topic, topic_id)
    if t is None:
        raise HTTPException(status_code=404, detail="议题不存在")
    sources = db.query(Source).filter(Source.topic_id == topic_id).order_by(Source.id.asc()).all()
    legacy = legacy_projections(t.claims or [])
    return {
        # 只读兼容：旧管理表单读取的三个字段，由 claims 派生，不做独立存储
        "facts": legacy["facts"],
        "opinions": legacy["opinions"],
        "hypotheses": legacy["hypotheses"],
        "id": t.id,
        "title": t.title,
        "domain": t.domain,
        "summary": t.summary,
        "epigraph": t.epigraph or "",
        "context": t.context,
        "judgment_prompt": t.judgment_prompt or "",
        "claims": t.claims or [],
        "challenge_groups": t.challenge_groups or [],
        "stakeholders": t.stakeholders or [],
        "options": t.options or [],
        "stance_opposites": t.stance_opposites or {},
        "consideration_dimensions": t.consideration_dimensions or [],
        "feedback_note": t.feedback_note or "",
        "related_reading": t.related_reading or [],
        "related_topic_ids": t.related_topic_ids or [],
        "sources": [source_payload(s) for s in sources],
        "status": t.status,
        "version": t.version,
        "reviewer": t.reviewer,
        "review_note": t.review_note,
    }


@router.put("/topics/{topic_id}")
def update_topic(
    topic_id: str,
    body: dict,
    db: DBSession = Depends(get_db),
    admin: User = Depends(require_admin_user),
):
    """修改议题内容（含已发布议题）：保持原状态，版本号 +1，动作写入审核日志。"""
    topic = db.get(Topic, topic_id)
    if topic is None:
        raise HTTPException(status_code=404, detail="议题不存在")
    # 旧管理表单仍提交 facts/opinions/hypotheses：当请求没有显式 claims 时，
    # 以现有 claims 的旧视图为底、覆盖表单提交的三块，再转换为 claims 写回。
    # 这样旧表单的修改不会静默丢失；显式 claims 优先，旧字段仅作只读兼容。
    if topic.claims and "claims" not in body and any(
        key in body for key in ("facts", "opinions", "hypotheses")
    ):
        legacy_view = legacy_projections(topic.claims)
        for key in ("facts", "opinions", "hypotheses"):
            if key in body:
                legacy_view[key] = body[key]
        body["claims"] = legacy_claims_from_fields(legacy_view, existing=topic.claims)
    # 表单未覆盖的板块沿用现有内容，避免误清挑战脚本等后台数据
    # 旧格式议题没有 claims：不补空列表，让加载器继续走旧格式转换
    carried = [
        ("judgment_prompt", ""),
        ("challenge_groups", []),
        ("stakeholders", []),
        ("related_topic_ids", []),
        ("consideration_dimensions", []),
        ("feedback_note", ""),
        ("related_reading", []),
        ("stance_opposites", {}),
        ("options", []),
    ]
    if topic.claims:
        carried.insert(1, ("claims", []))
    for key, default in carried:
        if key not in body:
            body[key] = getattr(topic, key) or default
    # “暂不判断”由后端追加，不属于内容；回传的选项（含沿用的现有选项）先去掉它再校验
    body["options"] = [o for o in body["options"] or []
                       if (o.get("id") or o.get("key")) != "undecided" or o.get("kind") != "defer"]
    if "sources" not in body:
        existing = db.query(Source).filter(Source.topic_id == topic_id).order_by(Source.id.asc()).all()
        body["sources"] = [source_payload(s) for s in existing]
    body["claims"] = _keep_reviewed_verification(topic, body.get("claims"))
    try:
        data = validate_topic_dict(body, allow_verified=True,
                                   check_coverage=bool(body.get("claims")))
    except TopicValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if data["id"] != topic_id:
        raise HTTPException(status_code=422, detail="议题 id 不可修改")

    new_version = topic.version + 1
    for key, value in _topic_fields(data).items():
        setattr(topic, key, value)
    topic.version = new_version

    if "sources" in body:
        db.query(Source).filter(Source.topic_id == topic_id).delete(synchronize_session=False)
        db.flush()  # 先落删除，再按同一 id 重建，避免与旧行冲突
        for s in data["sources"]:
            db.add(_source_row(topic_id, s))
    _log(db, topic_id, "edit", admin.username, f"修改议题内容，版本 v{new_version}")
    db.commit()
    return {"id": topic.id, "status": topic.status, "version": new_version}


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
    verified = _verify_claims(topic, body.verified_claim_ids, body.reviewer, body.note)
    topic.status = "published"
    topic.reviewer = body.reviewer
    topic.review_note = body.note
    topic.offline_reason = ""
    note = body.note
    if verified:
        note = f"{note}（人工确认 {verified} 条事实）".strip()
    _log(db, topic.id, "publish", body.reviewer, note)
    # 新议题上线 → 通知开启提醒的用户
    if was_draft:
        for u in db.query(User).all():
            notify.notify(db, u.id, "topic", f"新议题上线：「{topic.title}」", topic.id, user=u)
    db.commit()
    return {
        "id": topic.id,
        "status": topic.status,
        "reviewer": topic.reviewer,
        "verified_claims": verified,
    }


def _keep_reviewed_verification(topic: Topic, claims):
    """编辑时只保留人工审核过、且文本未改动的 verified；其余一律退回 pending。

    verified 只能来自发布时的人工审核（publish 的 verified_claim_ids），
    编辑接口不能借道把事实直接写成已核验。
    """
    if not isinstance(claims, list):
        return claims
    reviewed = {
        c.get("id"): c.get("text")
        for c in (topic.claims or [])
        if c.get("kind") == "fact" and c.get("verification") == "verified"
    }
    out = []
    for c in claims:
        if isinstance(c, dict) and c.get("verification") == "verified":
            if reviewed.get(c.get("id"), object()) != c.get("text"):
                c = {**c, "verification": "pending", "verification_note": "内容已修改，待重新人工审核"}
        out.append(c)
    return out


def _verify_claims(topic: Topic, claim_ids: list[str], reviewer: str, note: str) -> int:
    """人工审核人在发布时逐条确认事实。程序不会自行把任何一条标为 verified。"""
    wanted = set(claim_ids or [])
    if not wanted:
        return 0
    claims = [dict(c) for c in (topic.claims or [])]
    known = {c.get("id") for c in claims}
    missing = wanted - known
    if missing:
        raise HTTPException(status_code=422, detail=f"未知的 claim：{sorted(missing)}")
    marked = 0
    for c in claims:
        if c.get("id") not in wanted:
            continue
        if c.get("kind") != "fact":
            raise HTTPException(
                status_code=422, detail=f"{c.get('id')} 不是事实 claim，不能标记为已核验"
            )
        if c.get("verification") == "verified":
            continue
        c["verification"] = "verified"
        c["verification_note"] = "、".join(filter(None, [f"人工审核：{reviewer}", note]))
        marked += 1
    topic.claims = claims
    return marked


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
