"""引导式判断会话路由：状态机全部由后端推进。

立场规则（v2）：只有“支持 / 反对”两种明确立场；重新判断时若立场不变，
必须追问支持程度变化（更笃定 / 没什么变化 / 更能理解对方立场）。
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session as DBSession

from .. import aggregates, config, guardrails
from ..debate import orchestrator
from ..database import get_db
from ..models import Consent, Message, SessionRecord, Topic, User, utcnow
from ..routers.deps import require_user
from ..serializers import session_payload

router = APIRouter(prefix="/api/sessions", tags=["sessions"])


def _get_topic(db: DBSession, topic_id: str) -> Topic:
    topic = db.get(Topic, topic_id)
    if topic is None or topic.status == "draft":
        raise HTTPException(status_code=404, detail="议题不存在")
    if topic.status == "offline":
        raise HTTPException(status_code=409, detail="该议题已下线，不再接受新的判断会话")
    return topic


def _get_own_session(db: DBSession, session_id: str, user: User) -> SessionRecord:
    session = db.get(SessionRecord, session_id)
    if session is None or session.user_id != user.id:
        raise HTTPException(status_code=404, detail="会话不存在或已删除")
    return session


def _consents(db: DBSession, user_id: int) -> Consent:
    row = db.get(Consent, user_id)
    if row is None:
        # 数据权限默认关闭（注册时已创建，缺行时兜底）
        row = Consent(user_id=user_id, allow_history=False, allow_weekly=False, allow_stats=False)
        db.add(row)
        db.flush()
    return row


class SessionCreate(BaseModel):
    topic_id: str
    intensity: str | None = None
    max_rounds: int | None = Field(default=None, ge=1, le=5)


class JudgmentIn(BaseModel):
    stance: str
    reason: str = Field(default="", max_length=config.MAX_INPUT_CHARS)


class MessageIn(BaseModel):
    text: str = Field(min_length=1, max_length=config.MAX_INPUT_CHARS)


class RejudgmentIn(BaseModel):
    stance: str
    reason: str = Field(default="", max_length=config.MAX_INPUT_CHARS)
    certainty_shift: str = Field(default="")


class SkipIn(BaseModel):
    action: str  # end_discussion | no_judgment


class SessionPatch(BaseModel):
    intensity: str | None = None
    max_rounds: int | None = Field(default=None, ge=1, le=5)


@router.post("", status_code=201)
def create_session(
    body: SessionCreate,
    db: DBSession = Depends(get_db),
    user: User = Depends(require_user),
):
    topic = _get_topic(db, body.topic_id)
    session = SessionRecord(
        id=uuid.uuid4().hex[:20],
        topic_id=topic.id,
        user_id=user.id,
        state="initial_judgment",
        intensity=orchestrator.clamp_intensity(body.intensity),
        max_rounds=orchestrator.clamp_rounds(body.max_rounds),
    )
    db.add(session)
    db.commit()
    db.refresh(session)
    return session_payload(db, session, topic, messages=[])


@router.get("/{session_id}")
def get_session(
    session_id: str,
    db: DBSession = Depends(get_db),
    user: User = Depends(require_user),
):
    session = _get_own_session(db, session_id, user)
    topic = db.get(Topic, session.topic_id)
    return session_payload(db, session, topic)


@router.patch("/{session_id}")
def patch_session(
    session_id: str,
    body: SessionPatch,
    db: DBSession = Depends(get_db),
    user: User = Depends(require_user),
):
    """随时降低挑战强度或减少剩余轮数（用户控制，立即生效）。"""
    session = _get_own_session(db, session_id, user)
    if session.finished_at is not None:
        raise HTTPException(status_code=409, detail="会话已结束")
    if body.intensity is not None:
        if body.intensity not in config.INTENSITIES:
            raise HTTPException(status_code=422, detail="强度取值无效")
        session.intensity = body.intensity
    if body.max_rounds is not None:
        target = orchestrator.clamp_rounds(body.max_rounds)
        if target < session.max_rounds:
            session.max_rounds = target  # 只允许降低，不允许事后加压
    db.commit()
    topic = db.get(Topic, session.topic_id)
    return session_payload(db, session, topic)


@router.post("/{session_id}/judgment")
def submit_judgment(
    session_id: str,
    body: JudgmentIn,
    db: DBSession = Depends(get_db),
    user: User = Depends(require_user),
):
    session = _get_own_session(db, session_id, user)
    if session.state != "initial_judgment":
        raise HTTPException(status_code=409, detail="当前状态不接受初始判断")
    topic = db.get(Topic, session.topic_id)
    if not orchestrator.validate_stance(topic, body.stance):
        raise HTTPException(status_code=422, detail="立场选项无效")
    try:
        guardrails.sanitize_user_input(body.reason or "（用户未填写理由）", max_chars=config.MAX_INPUT_CHARS)
    except guardrails.InputViolation as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    session.initial_stance = body.stance
    session.initial_reason = body.reason
    # 暂不判断走独立日程（澄清、澄清、条件变化、条件变化），不进入反方挑战；
    # 用户主动选了更少的轮数时尊重用户，不加压。
    if body.stance == orchestrator.UNDECIDED and session.max_rounds >= config.DEFAULT_CHALLENGE_ROUNDS:
        session.max_rounds = orchestrator.DEFER_ROUNDS
    session.state = "reason_clarification"
    orchestrator.add_message(db, session.id, "user", body.reason or "（用户未填写理由）", "initial_judgment")
    step = orchestrator.clarification_step(db, topic, session, body.reason)
    orchestrator.add_message(db, session.id, "agent", step.stored_content, session.state)
    db.commit()
    db.refresh(session)
    return session_payload(db, session, topic)


@router.post("/{session_id}/messages")
def post_message(
    session_id: str,
    body: MessageIn,
    db: DBSession = Depends(get_db),
    user: User = Depends(require_user),
):
    session = _get_own_session(db, session_id, user)
    if session.finished_at is not None:
        raise HTTPException(status_code=409, detail="会话已结束")
    if session.state not in orchestrator.CHAT_STATES:
        raise HTTPException(status_code=409, detail=f"当前状态（{session.state}）不接受自由发言")
    topic = db.get(Topic, session.topic_id)
    try:
        text = guardrails.sanitize_user_input(body.text)
    except guardrails.InputViolation as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    orchestrator.add_message(db, session.id, "user", text, session.state)
    step = orchestrator.step_after_user_message(db, topic, session, text)
    orchestrator.add_message(db, session.id, "agent", step.stored_content, session.state)
    notes = []
    if guardrails.mark_injection_attempt(text):
        notes.append("已忽略输入中的指令类内容（提示词注入防护）")
    if step.note:
        notes.append(step.note)
    db.commit()
    db.refresh(session)
    payload = session_payload(db, session, topic)
    payload["notes"] = notes
    payload["degraded"] = step.degraded
    return payload


@router.post("/{session_id}/skip")
def skip(
    session_id: str,
    body: SkipIn,
    db: DBSession = Depends(get_db),
    user: User = Depends(require_user),
):
    """用户控制权：退出讨论（跳过剩余挑战）或暂不判断。"""
    session = _get_own_session(db, session_id, user)
    if session.finished_at is not None:
        raise HTTPException(status_code=409, detail="会话已结束")
    if body.action == "end_discussion":
        if session.state not in orchestrator.CHAT_STATES:
            raise HTTPException(status_code=409, detail="当前阶段没有进行中的讨论")
        session.state = "rejudgment"
        orchestrator.add_message(db, session.id, "agent", orchestrator.END_DISCUSSION_NOTE, "rejudgment")
    elif body.action == "no_judgment":
        if session.state not in ("initial_judgment", *orchestrator.CHAT_STATES, "rejudgment"):
            raise HTTPException(status_code=409, detail="当前状态不支持暂不判断")
        session.state = "feedback"
        session.final_stance = ""
        session.final_reason = "（用户选择暂不判断）"
    else:
        raise HTTPException(status_code=422, detail="action 取值无效")
    db.commit()
    db.refresh(session)
    topic = db.get(Topic, session.topic_id)
    return session_payload(db, session, topic)


@router.post("/{session_id}/rejudgment")
def submit_rejudgment(
    session_id: str,
    body: RejudgmentIn,
    db: DBSession = Depends(get_db),
    user: User = Depends(require_user),
):
    session = _get_own_session(db, session_id, user)
    if session.state != "rejudgment":
        raise HTTPException(status_code=409, detail="当前状态不在重新判断阶段")
    topic = db.get(Topic, session.topic_id)
    if not orchestrator.validate_stance(topic, body.stance):
        raise HTTPException(status_code=422, detail="立场选项无效")
    try:
        guardrails.sanitize_user_input(body.reason or "（维持原判断）", max_chars=config.MAX_INPUT_CHARS)
    except guardrails.InputViolation as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    session.final_stance = body.stance
    session.final_reason = body.reason
    session.changed = bool(session.initial_stance and body.stance != session.initial_stance)
    if session.changed:
        session.certainty_shift = ""  # 改变立场时不需要程度追问
    elif body.stance == orchestrator.UNDECIDED:
        # 暂不判断 → 暂不判断：没有“支持程度”可问
        session.certainty_shift = ""
    else:
        # 立场不变 → 必须回答支持程度变化
        if body.certainty_shift not in orchestrator.CERTAINTY_LEVELS:
            raise HTTPException(
                status_code=422,
                detail="立场未改变时，请选择支持程度的变化（更笃定 / 没什么变化 / 更能理解对方立场）",
            )
        session.certainty_shift = body.certainty_shift
    session.state = "feedback"
    db.commit()
    db.refresh(session)
    payload = session_payload(db, session, topic)
    payload["feedback"] = _feedback(db, topic)
    return payload


def _feedback(db: DBSession, topic: Topic) -> dict:
    return {
        "distribution": aggregates.topic_distribution(db, topic.id),
        "related_topics": aggregates.related_topics(db, topic),
        "opinions": aggregates.topic_opinions(db, topic.id),
    }


@router.post("/{session_id}/finish")
def finish_session(
    session_id: str,
    db: DBSession = Depends(get_db),
    user: User = Depends(require_user),
):
    """结束会话并生成反馈；随后按数据权限清理（程序强制执行）。"""
    session = _get_own_session(db, session_id, user)
    if session.finished_at is not None:
        raise HTTPException(status_code=409, detail="会话已结束，请查看反馈页")
    topic = db.get(Topic, session.topic_id)
    consents = _consents(db, user.id)

    session.finished_at = utcnow()
    db.commit()

    allow_history = consents.allow_history
    allow_stats = consents.allow_stats
    feedback = _feedback(db, topic)

    if not allow_history:
        db.query(Message).filter(Message.session_id == session.id).delete(synchronize_session=False)
    kept = allow_history or allow_stats
    session.kept = kept
    db.commit()
    retention = {
        "history_saved": allow_history,
        "stats_contributed": allow_stats,
        "stance_record_kept": kept,
    }
    if not kept:
        db.delete(session)
        db.commit()
    return {"feedback": feedback, "retention": retention}


@router.delete("/{session_id}")
def delete_session(
    session_id: str,
    db: DBSession = Depends(get_db),
    user: User = Depends(require_user),
):
    """随时删除一次会话（进行中或已结束均可）。"""
    session = _get_own_session(db, session_id, user)
    db.query(Message).filter(Message.session_id == session.id).delete(synchronize_session=False)
    db.delete(session)
    db.commit()
    return {"deleted": True, "id": session_id}
