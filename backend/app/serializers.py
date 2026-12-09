"""响应序列化。"""

from __future__ import annotations

from sqlalchemy.orm import Session as DBSession

from .models import Debate, DebateMessage, DebateParticipant, Message, SessionRecord, Source, Topic, utcnow
from .topic_loader import legacy_projections
from .debate.challenge_turn import turn_content
from .debate.orchestrator import CERTAINTY_LABELS, PHASE_STATE_LABELS, message_turn, stance_label


def _iso_utc(dt) -> str:
    """SQLite 读回的 naive datetime 一律按 UTC 解释，输出带 +00:00 的 ISO 串。"""
    from datetime import UTC

    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.isoformat()


def source_payload(s: Source) -> dict:
    """来源只描述“这是哪份材料”；是否可信由引用它的 claim.verification 表达。"""
    return {
        "id": s.id.split("::", 1)[1] if "::" in s.id else s.id,
        "title": s.title,
        "url": s.url,
        "source_type": s.source_type,
        "publisher": s.publisher,
        "published_at": s.published_at,
        "language": s.language,
        "checked_at": s.checked_at,
        "note": s.note,
    }


def topic_card(topic: Topic, participants_n: int | None = None, participated: bool | None = None) -> dict:
    card = {
        "id": topic.id,
        "title": topic.title,
        "domain": topic.domain,
        "summary": topic.summary,
        "epigraph": topic.epigraph,
        "status": topic.status,
        "version": topic.version,
        "reviewer": topic.reviewer,
        "options": topic.options,
    }
    if participants_n is not None:
        card["participants"] = participants_n
    if participated is not None:
        card["participated"] = participated
    return card


def topic_payload(topic: Topic, sources: list[Source]) -> dict:
    """议题详情。claims 是唯一的材料视图：每条都带自己的核验状态。

    challenge_groups 不对外暴露——提前给出挑战素材会让“挑战”失效。

    facts / opinions / hypotheses 是由 claims 派生的只读兼容视图（字段名沿用旧版），
    供尚未迁移的阅读页面使用；写入一律以 claims 为准，这三个字段不落库。
    source.verified 故意不输出：来源级核验已取消，核验状态只在 claim.verification 上，
    不能把 claim 的核验结果伪装成来源自身的核验。
    """
    legacy = legacy_projections(topic.claims or [])
    return {
        "facts": legacy["facts"],
        "opinions": legacy["opinions"],
        "hypotheses": legacy["hypotheses"],
        "id": topic.id,
        "title": topic.title,
        "domain": topic.domain,
        "summary": topic.summary,
        "epigraph": topic.epigraph,
        "context": topic.context,
        "question": topic.question or "",
        "judgment_prompt": topic.judgment_prompt,
        "claims": topic.claims or [],
        "stakeholders": topic.stakeholders,
        "options": topic.options,
        "stance_opposites": topic.stance_opposites,
        "consideration_dimensions": topic.consideration_dimensions or [],
        "feedback_note": topic.feedback_note or "",
        "related_reading": topic.related_reading or [],
        "related_topic_ids": topic.related_topic_ids,
        "status": topic.status,
        "version": topic.version,
        "reviewer": topic.reviewer,
        "review_note": topic.review_note,
        "sources": [source_payload(s) for s in sources],
    }


def message_payload(m: Message, topic: Topic, agent_label: str = "反方挑战 Agent（讨论辅助 · 非人类）") -> dict:
    turn = message_turn(m)
    payload = {
        "id": m.id,
        "role": m.role,
        "content": turn_content(turn) if turn else m.content,
        "state": m.state,
        "state_label": PHASE_STATE_LABELS.get(m.state, m.state),
        "agent_label": agent_label if m.role == "agent" else None,
        "created_at": m.created_at.isoformat(),
    }
    if turn:
        payload["turn"] = {k: v for k, v in turn.items() if k != "user_stance"}
        if turn.get("agent_stance") and m.state != "reason_clarification":
            payload["agent_stance_label"] = stance_label(topic, turn["agent_stance"])
    return payload


def session_payload(
    db: DBSession,
    session: SessionRecord,
    topic: Topic,
    messages: list[Message] | None = None,
) -> dict:
    if messages is None:
        messages = (
            db.query(Message)
            .filter(Message.session_id == session.id)
            .order_by(Message.id.asc())
            .all()
        )
    return {
        "id": session.id,
        "topic_id": session.topic_id,
        "state": session.state,
        "state_label": PHASE_STATE_LABELS.get(session.state, session.state),
        "initial_stance": session.initial_stance,
        "initial_stance_label": stance_label(topic, session.initial_stance) if session.initial_stance else "",
        "initial_reason": session.initial_reason,
        "final_stance": session.final_stance,
        "final_stance_label": stance_label(topic, session.final_stance) if session.final_stance else "",
        "final_reason": session.final_reason,
        "changed": session.changed,
        "certainty_shift": session.certainty_shift,
        "certainty_label": CERTAINTY_LABELS.get(session.certainty_shift, ""),
        "intensity": session.intensity,
        "max_rounds": session.max_rounds,
        "rounds_used": session.rounds_used,
        "finished": session.finished_at is not None,
        "finished_at": session.finished_at.isoformat() if session.finished_at else None,
        "kept": bool(session.kept),
        "created_at": session.created_at.isoformat(),
        "messages": [message_payload(m, topic) for m in messages],
        "topic": topic_card(topic),
    }


def debate_payload(
    db: DBSession,
    debate: Debate,
    topic: Topic,
    viewer_user_id: int | None = None,
    messages: list[DebateMessage] | None = None,
) -> dict:
    participants = (
        db.query(DebateParticipant)
        .filter(DebateParticipant.debate_id == debate.id)
        .order_by(DebateParticipant.side.asc())
        .all()
    )
    if messages is None:
        messages = (
            db.query(DebateMessage)
            .filter(DebateMessage.debate_id == debate.id)
            .order_by(DebateMessage.id.asc())
            .all()
        )
    viewer_side = None
    for p in participants:
        if p.kind == "user" and viewer_user_id is not None and p.user_id == viewer_user_id:
            viewer_side = p.side
    parts = []
    for p in participants:
        parts.append(
            {
                "side": p.side,
                "kind": p.kind,
                "nickname": p.nickname,
                "stance": p.stance,
                "stance_label": stance_label(topic, p.stance),
                "stance_after": p.stance_after,
                "is_viewer": bool(viewer_side and p.side == viewer_side),
            }
        )
    return {
        "id": debate.id,
        "topic_id": debate.topic_id,
        "topic_title": topic.title,
        "topic": {
            "id": topic.id,
            "title": topic.title,
            "domain": topic.domain,
            "epigraph": topic.epigraph,
            "options": topic.options,
        },
        "mode": debate.mode,
        "status": debate.status,
        "intensity": debate.intensity,
        "max_rounds": debate.max_rounds,
        "end_reason": debate.end_reason,
        "deadline": _iso_utc(debate.deadline) if debate.deadline else None,
        "extension_request": dict(debate.extension_request or {}),
        "server_now": utcnow().isoformat(),
        "viewer_side": viewer_side,
        "participants": parts,
        "rounds": {
            "A": sum(1 for m in messages if m.side == "A" and m.kind == "user"),
            "B": sum(1 for m in messages if m.side == "B" and m.kind == "user"),
        },
        "messages": [
            {
                "id": m.id,
                "side": m.side,
                "kind": m.kind,
                "content": m.content,
                "round_no": m.round_no,
                "created_at": m.created_at.isoformat(),
            }
            for m in messages
        ],
        "created_at": debate.created_at.isoformat(),
    }
