"""辩论匹配：人 vs Agent（即时开局）与 人 vs 人（大厅排队）。

规则（由后端强制执行）：
- 匹配优先对立立场（两立场制下即“支持 vs 反对”）；同一用户不能与自己匹配；
- 轮流发言、轮数上限（每人 max_rounds）、强制结束/认输均由服务端校验；
- 人机辩论中 Agent 的回复与用户发言在同一次请求内返回；
- 辩论结束后按双方数据权限清理消息（仅双方都保留历史才保存）；
- 匹配成功、对方发言、辩论结束会按偏好触发站内通知。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session as DBSession

from . import config, notify
from .debate import agent_reply
from .models import (
    Debate,
    DebateMessage,
    DebateParticipant,
    LobbyEntry,
    Topic,
    User,
    utcnow,
)


def _new_id() -> str:
    return uuid.uuid4().hex[:20]


def _as_utc(dt: datetime) -> datetime:
    """SQLite 读回的 datetime 不带时区；库内一律按 UTC 解释。"""
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def create_agent_debate(
    db: DBSession,
    topic: Topic,
    user_id: int,
    nickname: str,
    stance: str,
    intensity: str,
    max_rounds: int,
) -> Debate:
    debate = Debate(
        id=_new_id(),
        topic_id=topic.id,
        mode="agent",
        status="active",
        intensity=intensity if intensity in config.INTENSITIES else "balanced",
        # 0 = 不限轮数（由用户决定何时结束）；其余按配置范围 clamp
        max_rounds=0 if int(max_rounds) <= 0 else max(
            config.MIN_CHALLENGE_ROUNDS, min(config.MAX_CHALLENGE_ROUNDS, int(max_rounds))
        ),
        deadline=utcnow() + timedelta(seconds=config.AGENT_DEBATE_SECONDS),
    )
    db.add(debate)
    db.flush()
    raw_opposite = (topic.stance_opposites or {}).get(stance)
    agent_stance = None
    if raw_opposite:
        targets = raw_opposite if isinstance(raw_opposite, list) else [raw_opposite]
        agent_stance = targets[0]
    if not agent_stance:
        for o in topic.options or []:
            if o.get("key") not in (stance, "undecided"):
                agent_stance = o["key"]
                break
        agent_stance = agent_stance or stance
    db.add(
        DebateParticipant(
            debate_id=debate.id,
            side="A",
            kind="user",
            user_id=user_id,
            nickname=(nickname or "匿名用户")[:40],
            stance=stance,
        )
    )
    db.add(
        DebateParticipant(
            debate_id=debate.id,
            side="B",
            kind="agent",
            user_id=None,
            nickname="反方 Agent",
            stance=agent_stance,
        )
    )
    db.commit()
    return debate


def join_lobby(
    db: DBSession,
    topic: Topic,
    user_id: int,
    nickname: str,
    stance: str,
) -> LobbyEntry | Debate:
    """进入匹配队列；若能匹配则直接返回 Debate（已提交），否则返回排队条目（未提交）。"""
    waiting = (
        db.query(LobbyEntry)
        .filter(LobbyEntry.topic_id == topic.id, LobbyEntry.status == "waiting")
        .order_by(LobbyEntry.joined_at.asc())
        .all()
    )
    raw_opposites = (topic.stance_opposites or {}).get(stance, [])
    opposites = set(raw_opposites if isinstance(raw_opposites, list) else [raw_opposites])
    candidates = [w for w in waiting if w.user_id != user_id]
    pick = None
    for w in candidates:
        if w.stance in opposites:
            pick = w
            break
    if pick is None and candidates:
        pick = candidates[0]

    if pick is None:
        entry = LobbyEntry(
            id=_new_id(),
            topic_id=topic.id,
            user_id=user_id,
            nickname=(nickname or "匿名用户")[:40],
            stance=stance,
            status="waiting",
        )
        db.add(entry)
        db.commit()
        return entry

    debate = Debate(
        id=_new_id(),
        topic_id=topic.id,
        mode="human",
        status="active",
        intensity="balanced",
        max_rounds=config.DEFAULT_CHALLENGE_ROUNDS,
        deadline=utcnow() + timedelta(seconds=config.HUMAN_DEBATE_SECONDS),
    )
    db.add(debate)
    db.flush()
    db.add(
        DebateParticipant(
            debate_id=debate.id,
            side="A",
            kind="user",
            user_id=pick.user_id,
            nickname=pick.nickname or "匿名用户",
            stance=pick.stance,
        )
    )
    db.add(
        DebateParticipant(
            debate_id=debate.id,
            side="B",
            kind="user",
            user_id=user_id,
            nickname=(nickname or "匿名用户")[:40],
            stance=stance,
        )
    )
    pick.status = "matched"
    pick.debate_id = debate.id
    db.commit()
    # 通知双方（按各自偏好）
    notify.notify(db, pick.user_id, "match", f"辩论已匹配：「{topic.title}」，请进入辩论房间", debate.id)
    notify.notify(db, user_id, "match", f"辩论已匹配：「{topic.title}」，请进入辩论房间", debate.id)
    db.commit()
    return debate


def convert_lobby_to_agent(
    db: DBSession,
    topic: Topic,
    entry: LobbyEntry,
    intensity: str,
    max_rounds: int,
) -> Debate:
    entry.status = "cancelled"
    debate = create_agent_debate(
        db, topic, entry.user_id, entry.nickname, entry.stance, intensity, max_rounds
    )
    return debate


def lobby_wait_seconds(entry: LobbyEntry) -> int:
    return max(0, int((utcnow() - entry.joined_at).total_seconds()))


def debate_participants(db: DBSession, debate_id: str) -> dict[str, DebateParticipant]:
    rows = (
        db.query(DebateParticipant)
        .filter(DebateParticipant.debate_id == debate_id)
        .all()
    )
    return {r.side: r for r in rows}


def debate_messages(db: DBSession, debate_id: str) -> list[DebateMessage]:
    return (
        db.query(DebateMessage)
        .filter(DebateMessage.debate_id == debate_id)
        .order_by(DebateMessage.id.asc())
        .all()
    )


def user_side_message_count(db: DBSession, debate_id: str, side: str) -> int:
    return (
        db.query(DebateMessage)
        .filter(
            DebateMessage.debate_id == debate_id,
            DebateMessage.side == side,
            DebateMessage.kind == "user",
        )
        .count()
    )


def current_turn_side(db: DBSession, debate: Debate, participants: dict[str, DebateParticipant]) -> str | None:
    """当前应该发言的一方。人机模式下始终轮到人类（Agent 在同请求内自动回复）。"""
    if debate.status != "active":
        return None
    if debate.mode == "agent":
        agent = next((p for p in participants.values() if p.kind == "agent"), None)
        if agent:
            return "A" if agent.side == "B" else "B"
        return None
    last = (
        db.query(DebateMessage)
        .filter(DebateMessage.debate_id == debate.id)
        .order_by(DebateMessage.id.desc())
        .first()
    )
    if last is None:
        return "A"
    return "B" if last.side == "A" else "A"


def agent_debate_reply(
    db: DBSession,
    topic: Topic,
    debate: Debate,
    agent: DebateParticipant,
    history: list[dict],
    user_text: str,
) -> tuple[str, bool, str | None]:
    """人机辩论中 Agent 的回复；失败或违规时回退脚本。"""
    round_no = user_side_message_count(db, debate.id, "A" if agent.side == "B" else "B")
    return agent_reply.generate_reply(topic, debate, agent, history, user_text, round_no)


def opponent_of(db: DBSession, participant: DebateParticipant) -> DebateParticipant | None:
    return (
        db.query(DebateParticipant)
        .filter(
            DebateParticipant.debate_id == participant.debate_id,
            DebateParticipant.side != participant.side,
        )
        .first()
    )


def expire_if_due(db: DBSession, debate: Debate) -> bool:
    """超过 deadline 的进行中辩论立即结束；返回本次是否刚结束。"""
    if debate.status != "active" or debate.deadline is None:
        return False
    if utcnow() <= _as_utc(debate.deadline):
        return False
    debate.status = "finished"
    debate.end_reason = "timeout"
    debate.finished_at = utcnow()
    debate.extension_request = {}
    for p in debate_participants(db, debate.id).values():
        p.finished = True
    return True


def request_extension(db: DBSession, debate: Debate, applicant: DebateParticipant, minutes: int) -> None:
    """剩余 ≤ EXTEND_REMIND_SECONDS 时，一方可向对手申请延长 minutes 分钟。"""
    if debate.mode != "human":
        raise ValueError("只有人人辩论可以申请延长")
    if debate.status != "active" or debate.deadline is None:
        raise ValueError("辩论已结束")
    if (_as_utc(debate.deadline) - utcnow()).total_seconds() > config.EXTEND_REMIND_SECONDS:
        raise ValueError("剩余时间多于 2 分钟，暂不能申请延长")
    if minutes < 1 or minutes > config.MAX_EXTEND_MINUTES:
        raise ValueError(f"延长时长须为 1–{config.MAX_EXTEND_MINUTES} 的整数分钟")
    debate.extension_request = {"side": applicant.side, "minutes": int(minutes)}
    opp = opponent_of(db, applicant)
    if opp is not None and opp.user_id is not None:
        notify.notify(
            db, opp.user_id, "turn",
            f"对方申请将本场辩论延长 {int(minutes)} 分钟，请回到辩论房间处理",
            debate.id,
        )


def answer_extension(db: DBSession, debate: Debate, responder: DebateParticipant, accept: bool) -> bool:
    """对手答复；同意则 deadline 顺延。返回是否生效。"""
    req = dict(debate.extension_request or {})
    if not req or req.get("side") == responder.side:
        raise ValueError("没有待处理的延长申请")
    debate.extension_request = {}
    if not accept:
        return False
    if debate.status != "active" or debate.deadline is None:
        raise ValueError("辩论已结束")
    debate.deadline = _as_utc(debate.deadline) + timedelta(minutes=int(req.get("minutes", 0)))
    return True


def notify_turn(db: DBSession, debate: Debate, speaker: DebateParticipant) -> None:
    """人 vs 人：发言后提醒对手轮到他。"""
    if debate.mode != "human":
        return
    opp = opponent_of(db, speaker)
    if opp is None or opp.user_id is None:
        return
    notify.notify(
        db,
        opp.user_id,
        "turn",
        f"「{debate.topic_id}」的辩论中对方已发言，轮到你了",
        debate.id,
    )


def notify_debate_end(db: DBSession, debate: Debate, actor: DebateParticipant | None) -> None:
    for p in debate_participants(db, debate.id).values():
        if p.kind != "user" or p.user_id is None:
            continue
        if actor is not None and p.id == actor.id:
            continue
        notify.notify(db, p.user_id, "debate_end", "与你辩论的对方已结束本场辩论，可记录辩论后立场", debate.id)


def purge_debate_messages_if_needed(db: DBSession, debate: Debate, consents_by_user: dict[int, bool]) -> bool:
    """辩论结束后的消息保留规则：仅当所有人类参与方都授权历史才保留。

    consents_by_user: {user_id: allow_history}
    返回是否已清理。
    """
    human_users = [
        p.user_id
        for p in debate_participants(db, debate.id).values()
        if p.kind == "user" and p.user_id is not None
    ]
    keep = all(consents_by_user.get(u, False) for u in human_users)
    if keep:
        return False
    db.query(DebateMessage).filter(DebateMessage.debate_id == debate.id).delete(
        synchronize_session=False
    )
    debate.messages_purged = True
    db.commit()
    return True


def expire_stale_lobby(db: DBSession, max_wait_minutes: int = 30) -> int:
    """清理超过时限仍无人匹配的排队条目（避免僵尸队列）。"""
    threshold = utcnow() - timedelta(minutes=max_wait_minutes)
    return (
        db.query(LobbyEntry)
        .filter(LobbyEntry.status == "waiting", LobbyEntry.joined_at < threshold)
        .update({"status": "cancelled"}, synchronize_session=False)
    )
