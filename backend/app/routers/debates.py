"""辩论路由：人 vs Agent（即时开局）与人 vs 人（大厅匹配）。

辩论后立场重定义（v2）：重新选择支持/反对；立场不变时必须回答
支持程度变化（更笃定自身立场 / 没什么变化 / 更能理解对方立场）。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session as DBSession

from .. import config, guardrails, matching, notify
from ..database import get_db
from ..models import Consent, Debate, DebateMessage, LobbyEntry, Opinion, Topic, User
from ..routers.deps import require_user
from ..serializers import debate_payload

router = APIRouter(prefix="/api/debates", tags=["debates"])


def _get_topic(db: DBSession, topic_id: str) -> Topic:
    topic = db.get(Topic, topic_id)
    if topic is None or topic.status == "draft":
        raise HTTPException(status_code=404, detail="议题不存在")
    if topic.status == "offline":
        raise HTTPException(status_code=409, detail="该议题已下线，辩论场已关闭")
    return topic


def _get_viewer_participation(db: DBSession, debate_id: str, user: User):
    from ..models import DebateParticipant

    return (
        db.query(DebateParticipant)
        .filter(
            DebateParticipant.debate_id == debate_id,
            DebateParticipant.user_id == user.id,
            DebateParticipant.kind == "user",
        )
        .first()
    )


class DebateCreate(BaseModel):
    topic_id: str
    mode: str  # agent | human
    stance: str
    nickname: str = Field(default="", max_length=40)
    intensity: str | None = None
    max_rounds: int | None = Field(default=None, ge=1, le=5)


class AgentConvertIn(BaseModel):
    intensity: str | None = None
    max_rounds: int | None = Field(default=None, ge=1, le=5)


class DebateMessageIn(BaseModel):
    content: str = Field(min_length=1, max_length=config.MAX_INPUT_CHARS)


class DebateFinishIn(BaseModel):
    reason: str = Field(default="user")  # user | agreed | withdraw | rounds


class StanceAfterIn(BaseModel):
    stance: str
    certainty_shift: str = Field(default="")


class ShareIn(BaseModel):
    content: str = Field(min_length=1, max_length=200)


@router.post("")
def create_debate(
    body: DebateCreate,
    db: DBSession = Depends(get_db),
    user: User = Depends(require_user),
):
    topic = _get_topic(db, body.topic_id)
    from ..debate.orchestrator import validate_stance

    if not validate_stance(topic, body.stance):
        raise HTTPException(status_code=422, detail="立场选项无效")
    if body.nickname and guardrails.mark_injection_attempt(body.nickname):
        raise HTTPException(status_code=422, detail="昵称包含不当内容")

    nickname = body.nickname or user.nickname or user.username
    if body.mode == "agent":
        # 人机辩论不设轮数：由用户决定何时结束（max_rounds=0 表示不限）
        debate = matching.create_agent_debate(
            db, topic, user.id, nickname, body.stance,
            body.intensity or "balanced", 0,
        )
        return {"status": "active", "debate": debate_payload(db, debate, topic, user.id)}
    if body.mode == "human":
        result = matching.join_lobby(db, topic, user.id, nickname, body.stance)
        if isinstance(result, Debate):
            return {"status": "matched", "debate": debate_payload(db, result, topic, user.id)}
        waiting_count = (
            db.query(LobbyEntry)
            .filter(
                LobbyEntry.topic_id == topic.id,
                LobbyEntry.status == "waiting",
                LobbyEntry.joined_at < result.joined_at,
            )
            .count()
        )
        return {
            "status": "waiting",
            "lobby": {
                "id": result.id,
                "topic_id": topic.id,
                "position": waiting_count + 1,
                "waited_seconds": matching.lobby_wait_seconds(result),
                "suggest_agent_after": config.LOBBY_SUGGEST_AGENT_AFTER_SECONDS,
            },
        }
    raise HTTPException(status_code=422, detail="mode 必须是 agent 或 human")


@router.get("/lobby/{lobby_id}")
def poll_lobby(
    lobby_id: str,
    db: DBSession = Depends(get_db),
    user: User = Depends(require_user),
):
    matching.expire_stale_lobby(db)
    db.commit()
    entry = db.get(LobbyEntry, lobby_id)
    if entry is None or entry.user_id != user.id:
        raise HTTPException(status_code=404, detail="排队条目不存在")
    if entry.status == "matched" and entry.debate_id:
        debate = db.get(Debate, entry.debate_id)
        topic = db.get(Topic, entry.topic_id)
        return {"status": "matched", "debate": debate_payload(db, debate, topic, user.id)}
    if entry.status == "cancelled":
        return {"status": "cancelled"}
    waiting_count = (
        db.query(LobbyEntry)
        .filter(
            LobbyEntry.topic_id == entry.topic_id,
            LobbyEntry.status == "waiting",
            LobbyEntry.joined_at < entry.joined_at,
        )
        .count()
    )
    return {
        "status": "waiting",
        "lobby": {
            "id": entry.id,
            "topic_id": entry.topic_id,
            "position": waiting_count + 1,
            "waited_seconds": matching.lobby_wait_seconds(entry),
            "suggest_agent_after": config.LOBBY_SUGGEST_AGENT_AFTER_SECONDS,
        },
    }


@router.delete("/lobby/{lobby_id}")
def cancel_lobby(
    lobby_id: str,
    db: DBSession = Depends(get_db),
    user: User = Depends(require_user),
):
    entry = db.get(LobbyEntry, lobby_id)
    if entry is None or entry.user_id != user.id:
        raise HTTPException(status_code=404, detail="排队条目不存在")
    if entry.status == "waiting":
        entry.status = "cancelled"
        db.commit()
    return {"status": entry.status}


@router.post("/lobby/{lobby_id}/to-agent")
def lobby_to_agent(
    lobby_id: str,
    body: AgentConvertIn,
    db: DBSession = Depends(get_db),
    user: User = Depends(require_user),
):
    """等待期间切换为人机对战（降级路径，避免用户干等）。"""
    entry = db.get(LobbyEntry, lobby_id)
    if entry is None or entry.user_id != user.id:
        raise HTTPException(status_code=404, detail="排队条目不存在")
    if entry.status == "matched":
        raise HTTPException(status_code=409, detail="已经匹配成功，请进入辩论房间")
    if entry.status != "waiting":
        raise HTTPException(status_code=409, detail="排队条目已取消")
    topic = db.get(Topic, entry.topic_id)
    debate = matching.convert_lobby_to_agent(
        db, topic, entry, body.intensity or "balanced", 0,
    )
    return {"status": "active", "debate": debate_payload(db, debate, topic, user.id)}


@router.get("/{debate_id}")
def get_debate(
    debate_id: str,
    db: DBSession = Depends(get_db),
    user: User = Depends(require_user),
):
    debate = db.get(Debate, debate_id)
    if debate is None or _get_viewer_participation(db, debate_id, user) is None:
        raise HTTPException(status_code=404, detail="辩论不存在")
    if matching.expire_if_due(db, debate):
        db.commit()
    topic = db.get(Topic, debate.topic_id)
    payload = debate_payload(db, debate, topic, user.id)
    payload["turn_side"] = matching.current_turn_side(
        db, debate, matching.debate_participants(db, debate.id)
    )
    return payload


@router.post("/{debate_id}/messages")
def post_debate_message(
    debate_id: str,
    body: DebateMessageIn,
    db: DBSession = Depends(get_db),
    user: User = Depends(require_user),
):
    debate = db.get(Debate, debate_id)
    me = _get_viewer_participation(db, debate_id, user)
    if debate is None or me is None:
        raise HTTPException(status_code=404, detail="辩论不存在")
    if matching.expire_if_due(db, debate):
        db.commit()
    if debate.status != "active":
        detail = "时间已到，本场辩论已结束" if debate.end_reason == "timeout" else "辩论已结束"
        raise HTTPException(status_code=409, detail=detail)
    topic = db.get(Topic, debate.topic_id)
    try:
        content = guardrails.sanitize_user_input(body.content, max_chars=500)
    except guardrails.InputViolation as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    participants = matching.debate_participants(db, debate.id)
    turn = matching.current_turn_side(db, debate, participants)
    if debate.mode == "agent" and me.side != "A":
        raise HTTPException(status_code=409, detail="人机辩论中由你先发言")
    if debate.mode == "human" and turn != me.side:
        raise HTTPException(status_code=409, detail="还没轮到你发言")
    if debate.max_rounds > 0 and matching.user_side_message_count(db, debate.id, me.side) >= debate.max_rounds:
        raise HTTPException(status_code=409, detail="你的发言轮数已用完，请结束辩论")

    round_no = matching.user_side_message_count(db, debate.id, me.side) + 1
    db.add(
        DebateMessage(
            debate_id=debate.id, side=me.side, kind="user",
            content=content, round_no=round_no,
        )
    )
    db.commit()

    notes = []
    if guardrails.mark_injection_attempt(content):
        notes.append("已忽略输入中的指令类内容（提示词注入防护）")

    if debate.mode == "agent":
        agent = next((p for p in participants.values() if p.kind == "agent"), None)
        if agent is not None:
            history = [
                {"role": "user" if m.kind == "user" else "agent", "content": m.content}
                for m in matching.debate_messages(db, debate.id)
            ]
            reply, degraded, note = matching.agent_debate_reply(
                db, topic, debate, agent, history, content
            )
            db.add(
                DebateMessage(
                    debate_id=debate.id, side=agent.side, kind="agent",
                    content=reply, round_no=round_no,
                )
            )
            db.commit()
            if note:
                notes.append(note)
            if degraded:
                notes.append("Agent 本条回复来自预设脚本（降级模式）")
    else:
        # 人 vs 人：提醒对手
        matching.notify_turn(db, debate, me)
        db.commit()

    payload = debate_payload(db, debate, topic, user.id)
    payload["notes"] = notes
    payload["turn_side"] = matching.current_turn_side(
        db, debate, matching.debate_participants(db, debate.id)
    )
    return payload


@router.post("/{debate_id}/finish")
def finish_debate(
    debate_id: str,
    body: DebateFinishIn,
    db: DBSession = Depends(get_db),
    user: User = Depends(require_user),
):
    debate = db.get(Debate, debate_id)
    me = _get_viewer_participation(db, debate_id, user)
    if debate is None or me is None:
        raise HTTPException(status_code=404, detail="辩论不存在")
    if matching.expire_if_due(db, debate):
        db.commit()
    if debate.status == "finished":
        raise HTTPException(status_code=409, detail="辩论已结束")
    if body.reason not in ("user", "agreed", "withdraw", "rounds"):
        raise HTTPException(status_code=422, detail="reason 取值无效")

    from ..models import utcnow

    debate.status = "finished"
    debate.finished_at = utcnow()
    debate.end_reason = body.reason
    for p in matching.debate_participants(db, debate.id).values():
        p.finished = True

    consents_by_user: dict[int, bool] = {}
    from ..models import DebateParticipant as DP

    for p in db.query(DP).filter(DP.debate_id == debate.id, DP.kind == "user").all():
        consent = db.get(Consent, p.user_id)
        consents_by_user[p.user_id] = bool(consent and consent.allow_history)
    purged = matching.purge_debate_messages_if_needed(db, debate, consents_by_user)
    matching.notify_debate_end(db, debate, me)
    db.commit()

    topic = db.get(Topic, debate.topic_id)
    payload = debate_payload(db, debate, topic, user.id)
    payload["messages_purged"] = purged
    if purged:
        payload["retention_note"] = "因双方未一致授权保存历史，辩论消息已删除（仅保留结局摘要）"
    return payload


class ExtendIn(BaseModel):
    minutes: int = Field(ge=1, le=config.MAX_EXTEND_MINUTES)


@router.post("/{debate_id}/extend")
def request_extension(
    debate_id: str,
    body: ExtendIn,
    db: DBSession = Depends(get_db),
    user: User = Depends(require_user),
):
    debate = db.get(Debate, debate_id)
    me = _get_viewer_participation(db, debate_id, user)
    if debate is None or me is None:
        raise HTTPException(status_code=404, detail="辩论不存在")
    if matching.expire_if_due(db, debate):
        db.commit()
    try:
        matching.request_extension(db, debate, me, body.minutes)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    db.commit()
    return {"status": "requested", "extension_request": debate.extension_request}


@router.post("/{debate_id}/extend/answer")
def answer_extension(
    debate_id: str,
    body: dict,
    db: DBSession = Depends(get_db),
    user: User = Depends(require_user),
):
    debate = db.get(Debate, debate_id)
    me = _get_viewer_participation(db, debate_id, user)
    if debate is None or me is None:
        raise HTTPException(status_code=404, detail="辩论不存在")
    accept = bool(body.get("accept"))
    try:
        applied = matching.answer_extension(db, debate, me, accept)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    db.commit()
    return {
        "status": "accepted" if applied else "rejected",
        "deadline": debate_payload(db, debate, db.get(Topic, debate.topic_id), user.id)["deadline"],
    }


@router.post("/{debate_id}/stance-after")
def set_stance_after(
    debate_id: str,
    body: StanceAfterIn,
    db: DBSession = Depends(get_db),
    user: User = Depends(require_user),
):
    debate = db.get(Debate, debate_id)
    me = _get_viewer_participation(db, debate_id, user)
    if debate is None or me is None:
        raise HTTPException(status_code=404, detail="辩论不存在")
    if debate.status != "finished":
        raise HTTPException(status_code=409, detail="辩论尚未结束")
    topic = db.get(Topic, debate.topic_id)
    from ..debate.orchestrator import CERTAINTY_LEVELS, validate_stance

    if not validate_stance(topic, body.stance):
        raise HTTPException(status_code=422, detail="立场选项无效")
    if body.stance == me.stance:
        if body.certainty_shift not in CERTAINTY_LEVELS:
            raise HTTPException(
                status_code=422,
                detail="立场未改变时，请选择支持程度的变化（更笃定 / 没什么变化 / 更能理解对方立场）",
            )
        me.certainty_after = body.certainty_shift
    else:
        me.certainty_after = ""
    me.stance_after = body.stance
    db.commit()
    return {"stance_after": me.stance_after, "certainty_after": me.certainty_after}


@router.post("/{debate_id}/share")
def share_debate_argument(
    debate_id: str,
    body: ShareIn,
    db: DBSession = Depends(get_db),
    user: User = Depends(require_user),
):
    """辩论结束后自愿把最有说服力的一条观点分享到观点墙。"""
    debate = db.get(Debate, debate_id)
    me = _get_viewer_participation(db, debate_id, user)
    if debate is None or me is None:
        raise HTTPException(status_code=404, detail="辩论不存在")
    try:
        content = guardrails.sanitize_user_input(body.content, max_chars=200)
    except guardrails.InputViolation as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    ok, _reason = guardrails.check_agent_output(content, 200)
    if not ok:
        raise HTTPException(status_code=422, detail="内容未通过发布检查，请修改后重试")
    opinion = Opinion(topic_id=debate.topic_id, user_id=user.id, content=content)
    db.add(opinion)
    db.commit()
    db.refresh(opinion)
    return {
        "id": opinion.id,
        "content": opinion.content,
        "likes": opinion.likes,
        "author_nickname": user.nickname or user.username,
    }
