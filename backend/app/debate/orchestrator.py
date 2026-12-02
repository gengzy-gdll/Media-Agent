"""Agent 编排器：状态机由后端规则执行，Agent 不直接决定状态。

状态流转（docs/ARCHITECTURE.md）：每个阶段走到哪里由预定义日程决定，
日程之外没有捷径：

  明确立场：C → CA → CC → CA → CC（按 max_rounds 截断，1–5 由用户控制）
  暂不判断：C → C  → CC → CC（max_rounds 固定为 4，全程不进反方挑战）
  C = 理由澄清，CA = 反方挑战，CC = 条件变化

每轮的发言素材来自议题预写的 challenge_groups：按 (stage, 目标立场) 过滤后
按 (sequence, group_key) 确定性选取；bridge 逐字前置，措辞按强度取 intensity=1/2。

约束由程序强制执行：
- 反方挑战轮数上限（默认 3，1–5 由用户控制）；
- 任何阶段用户都可以退出讨论 / 暂不判断 / 降低强度；
- 模型失败或输出违规时，回退到议题预写素材，并明确标注降级。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlalchemy.orm import Session as DBSession

from .. import config, guardrails, llm
from ..models import Message, Topic
from . import challenge_turn, prompts

logger = logging.getLogger(__name__)

STATES = (
    "initial_judgment",
    "reason_clarification",
    "counter_argument",
    "condition_change",
    "rejudgment",
    "feedback",
    "done",
)

# 立场不变时的支持程度变化（需求：不要模棱两可的立场；程度另问）
CERTAINTY_LEVELS = ("more_certain", "no_change", "understand_other")
CERTAINTY_LABELS = {
    "more_certain": "更笃定自身立场",
    "no_change": "没什么变化",
    "understand_other": "更能理解对方立场",
}

PHASE_STATE_LABELS = {
    "initial_judgment": "初始判断",
    "reason_clarification": "理由澄清",
    "counter_argument": "反方挑战",
    "condition_change": "条件变化",
    "rejudgment": "重新判断",
    "feedback": "反馈",
    "done": "完成",
}

# 用户发言发生在哪些状态
CHAT_STATES = ("reason_clarification", "counter_argument", "condition_change")

END_DISCUSSION_NOTE = "（已结束反方挑战，请进行重新判断。）"
RECAP_NOTE = "讨论到这里。重新判断由你自己决定，两种选择都合理。"

UNDECIDED = "undecided"

# 阶段日程。索引 0 的澄清在提交初始判断时立即给出。
STANCE_SCHEDULE = (
    "clarification",
    "counter_argument",
    "condition_change",
    "counter_argument",
    "condition_change",
)
DEFER_SCHEDULE = ("clarification", "clarification", "condition_change", "condition_change")
DEFER_ROUNDS = len(DEFER_SCHEDULE)

STAGE_STATES = {
    "clarification": "reason_clarification",
    "counter_argument": "counter_argument",
    "condition_change": "condition_change",
}

# 措辞强度 → 预写变体。犀利与平衡共用变体 2（契约只保留两级）。
INTENSITY_LEVEL = {"gentle": 1, "balanced": 2, "sharp": 2}


@dataclass
class AgentStep:
    content: str
    degraded: bool
    note: str | None = None
    turn: challenge_turn.ChallengeTurn | None = None

    @property
    def stored_content(self) -> str:
        if self.turn:
            return challenge_turn.encode_turn(self.turn)
        if self.degraded and not self.content.startswith("（降级模式"):
            return f"（降级模式）{self.content}"
        return self.content


def validate_stance(topic: Topic, stance: str) -> bool:
    return any(o.get("key") == stance for o in (topic.options or []))


def stance_label(topic: Topic, stance: str) -> str:
    for o in (topic.options or []):
        if o.get("key") == stance:
            return o.get("label", stance)
    return stance


def opposite_stance(topic: Topic, stance: str) -> str:
    mapping = topic.stance_opposites or {}
    raw = mapping.get(stance)
    if raw:
        targets = raw if isinstance(raw, list) else [raw]
        if targets:
            return targets[0]
    # 兜底：选一个不同的立场
    for o in (topic.options or []):
        if o.get("key") not in (stance, UNDECIDED):
            return o.get("key")
    return stance


def clamp_rounds(value: int | None, default: int = config.DEFAULT_CHALLENGE_ROUNDS) -> int:
    if value is None:
        return default
    return max(config.MIN_CHALLENGE_ROUNDS, min(config.MAX_CHALLENGE_ROUNDS, int(value)))


def clamp_intensity(value: str | None, default: str = "balanced") -> str:
    return value if value in config.INTENSITIES else default


def is_defer(session) -> bool:
    """初始判断为“暂不判断”的用户走独立日程：全程不进入反方挑战。"""
    return (session.initial_stance or "") == UNDECIDED


def schedule_for(session) -> tuple[str, ...]:
    full = DEFER_SCHEDULE if is_defer(session) else STANCE_SCHEDULE
    return full[: max(1, min(session.max_rounds, len(full)))]


def _stage_ordinal(session, index: int) -> int:
    """同一个阶段是第几次出现（首个为 0），用于在预写素材里轮换。"""
    stages = schedule_for(session)
    return stages[: index + 1].count(stages[index]) - 1


def select_group(topic: Topic, stage: str, stance: str, ordinal: int) -> dict | None:
    """确定性选取预写挑战分组：先按阶段与目标立场过滤，再按序号轮换。"""
    candidates = sorted(
        (
            g
            for g in (topic.challenge_groups or [])
            if g.get("stage") == stage
            and (not g.get("target_option_ids") or stance in g["target_option_ids"])
        ),
        key=lambda g: (g.get("sequence", 0), g.get("group_key", "")),
    )
    if not candidates:
        return None
    return candidates[ordinal % len(candidates)]


def group_text(group: dict | None, intensity: str) -> str | None:
    if not group:
        return None
    level = INTENSITY_LEVEL.get(intensity, 2)
    variants = {v.get("intensity"): v.get("text", "") for v in group.get("variants") or []}
    return variants.get(level) or variants.get(2) or next(iter(variants.values()), "") or None


def _bridge_of(group: dict | None) -> str:
    """bridge 逐字使用，只在缺少句末标点时补一个句号便于阅读。"""
    bridge = (group.get("bridge") or "").strip() if group else ""
    if bridge and bridge[-1] not in "。！？…；：":
        bridge += "。"
    return bridge


def _model_reply(system: str, text: str, history: list[dict], *,
                 max_tokens: int = config.MAX_AGENT_CHARS_SESSION * 2,
                 debug_stage: str | None = None) -> str:
    return llm.chat(system=system, user_content=guardrails.wrap_untrusted(text),
                    history=prompts.history_to_llm(history), max_tokens=max_tokens, debug_stage=debug_stage)


def _log_degraded(stage: str, reason: str, raw: str | None = None) -> None:
    logger.warning("Challenge Agent degraded stage=%s reason=%s", stage, reason)
    if raw is not None and config.LLM_LOG_REJECTED_REPLY:
        logger.warning("Challenge Agent rejected reply stage=%s preview=%r", stage, llm.safe_log_value(raw, 500))


def current_stance(topic: Topic, session, history: list[dict]) -> str:
    current = session.initial_stance or ""
    for message in reversed(history):
        if message.get("user_stance"):
            current = message["user_stance"]
            break
    return current


def _challenge_step(db, topic, session, text, *, stage: str, ordinal: int) -> AgentStep:
    history = session_history(db, session.id)
    current = current_stance(topic, session, history)
    opponent = opposite_stance(topic, current) if current != UNDECIDED else ""
    group = select_group(topic, stage, current, ordinal)
    fallback = group_text(group, session.intensity)

    raw = None
    reason = "model_disabled"
    if config.LLM_ENABLED:
        user_label = stance_label(topic, current)
        opening = stage == "clarification"
        condition = stage == "condition_change"
        system = prompts.challenge_prompt(topic, session.intensity, opening, condition, not text.strip())
        if opening:
            system += (
                f"\nreply_branches 的发言者是用户，立场为 {current}（{user_label}）。"
                f"每个 claim 都要给出用户坚持或限定「{user_label}」的具体回应。"
                f"reply、position 和 challenge 的发言者是 discussion 的挑战方。"
                f"如果进入挑战，先假设「{user_label}」已经实施，再质问用户为何接受它带来的具体损失。"
            )
        elif opponent:
            system += (
                f"\nreply_branches 的发言者是用户，立场为 {current}（{user_label}）。"
                f"每个 claim 都要给出用户坚持或限定「{user_label}」的具体回应。"
                f"reply、position 和 challenge 的发言者是反方，立场为 {opponent}（{stance_label(topic, opponent)}）。"
                f"如果进入挑战，先假设「{user_label}」已经实施，再质问用户为何接受它带来的具体损失。"
            )
            for stance in (o.get("key") for o in (topic.options or [])):
                if stance in (UNDECIDED, current) or not stance:
                    continue
                system += (
                    f" 用户明确改为 {stance} 时，你必须站 {opposite_stance(topic, stance)}，"
                    f"改为质问「{stance_label(topic, stance)}」的代价。"
                )
        reason = "invalid_model_response"
        try:
            max_tokens = config.MAX_AGENT_CHARS_SESSION * 2 if opening and not text.strip() else 3000
            debug_stage = "opening" if opening and ordinal == 0 else stage
            raw = _model_reply(system, text, history, max_tokens=max_tokens, debug_stage=debug_stage)
            turn, parse_error = challenge_turn.parse_turn_with_reason(
                raw, config.MAX_AGENT_CHARS_SESSION, require_position=False
            )
            reason = parse_error or reason
            if turn:
                phase = turn.pop("opening", None)
                if opening and phase is None:
                    phase = "counter_argument" if turn["reply"] and turn["position"] else "reason_clarification"
                change = turn.pop("stance_change", None)
                if change is not None:
                    if opening or not isinstance(change, dict):
                        reason = "invalid_stance_change"
                        raise ValueError("invalid stance change")
                    stance, quote = change.get("stance"), change.get("quote")
                    if not isinstance(stance, str) or not validate_stance(topic, stance) or stance == current:
                        reason = "invalid_changed_stance"
                        raise ValueError("invalid stance")
                    if not isinstance(quote, str) or not quote.strip() or quote not in text:
                        reason = "missing_stance_change_evidence"
                        raise ValueError("missing evidence")
                    current = stance
                    opponent = opposite_stance(topic, current)
                clarify = opening and phase == "reason_clarification"
                # 暂不判断全程不进入反方挑战：澄清阶段模型也不得自行转入挑战
                may_counter = bool(text.strip()) and not is_defer(session)
                valid_phase = (phase is None if not opening else
                               clarify or (phase == "counter_argument" and may_counter))
                original_reason = text.strip().rstrip("。.!！")
                if len(original_reason) >= 8:
                    for punctuation in "。.!！":
                        prefix = original_reason + punctuation
                        if turn["reply"].startswith(prefix):
                            turn["reply"] = turn["reply"][len(prefix):].lstrip()
                            break
                valid_body = not (turn["reply"] or turn["position"]) if clarify else bool(turn["reply"] and turn["position"])
                question = turn["challenge"]
                question_count = question.count("？") + question.count("?")
                question_limit = 1 if clarify else 2
                exact_echo = bool(turn["reply"]) and turn["reply"].rstrip("。.!！") == original_reason
                failures = (
                    (not valid_phase, "invalid_phase"),
                    (not valid_body, "invalid_reply_body"),
                    (not 1 <= question_count <= question_limit, f"question_count={question_count}"),
                    (exact_echo, "reply_echoes_user"),
                    (bool(opponent) and turn.get("agent_stance") != opponent, "stance_mismatch"),
                )
                reason = ",".join(label for failed, label in failures if failed)
                if not reason:
                    if clarify:
                        turn.pop("reply_branches", None)
                    turn["user_stance"] = current
                    bridge = _bridge_of(group)
                    if bridge and turn["reply"]:
                        turn["reply"] = bridge + turn["reply"]
                    elif bridge:
                        turn["challenge"] = bridge + turn["challenge"]
                    return AgentStep(challenge_turn.turn_content(turn), False, turn=turn)
        except llm.LLMError as exc:
            reason = str(exc)
        except ValueError:
            pass
    _log_degraded(stage, reason, raw)
    if fallback:
        return AgentStep(f"{_bridge_of(group)}{fallback}", True)
    if stage == "clarification":
        return AgentStep("你的判断主要依据什么？", True)
    return AgentStep("本轮未能生成反方发言。你可以继续说明理由，或结束讨论。", True)


def add_message(db: DBSession, session_id: str, role: str, content: str, state: str) -> Message:
    msg = Message(session_id=session_id, role=role, content=content, state=state)
    db.add(msg)
    return msg


def session_history(db: DBSession, session_id: str) -> list[dict]:
    rows = (
        db.query(Message)
        .filter(Message.session_id == session_id)
        .order_by(Message.id.asc())
        .all()
    )
    history = []
    for message in rows:
        turn = message_turn(message)
        content = challenge_turn.turn_content(turn) if turn else message.content
        history.append({"role": message.role, "content": content,
                        "user_stance": turn.get("user_stance") if turn else None})
    return history


def message_turn(message: Message) -> challenge_turn.ChallengeTurn | None:
    if message.role == "agent" and message.state in CHAT_STATES:
        return challenge_turn.read_turn(message.content)
    return None


def _recap_step(db, topic, session, user_text) -> AgentStep:
    raw = None
    reason = "model_disabled"
    if config.LLM_ENABLED:
        try:
            raw = _model_reply(prompts.recap_prompt(topic), user_text, session_history(db, session.id))
            if guardrails.check_agent_output(raw, config.MAX_AGENT_CHARS_SESSION)[0]:
                return AgentStep(raw.strip(), False)
            reason = "reply_guardrail_rejected"
        except llm.LLMError as exc:
            reason = str(exc)
    _log_degraded("recap", reason, raw)
    return AgentStep(RECAP_NOTE, True)


def step_after_user_message(
    db: DBSession,
    topic: Topic,
    session,
    user_text: str,
) -> AgentStep:
    """根据日程生成下一条 Agent 消息，并推进状态。

    调用方负责：先保存用户消息，再调用本函数，最后保存 Agent 消息与状态。
    """
    if session.state not in CHAT_STATES:
        raise ValueError(f"状态 {session.state} 不接受自由发言")

    stages = schedule_for(session)
    index = int(session.rounds_used or 0)
    if index >= len(stages):
        session.state = "rejudgment"
        return _recap_step(db, topic, session, user_text)

    stage = stages[index]
    session.rounds_used = index + 1
    session.state = STAGE_STATES[stage]
    return _challenge_step(db, topic, session, user_text, stage=stage, ordinal=_stage_ordinal(session, index))


def clarification_step(db: DBSession, topic: Topic, session, user_reason: str) -> AgentStep:
    """提交初始判断后立即给出的第一条（日程第 0 项）。"""
    stages = schedule_for(session)
    session.rounds_used = 1
    session.state = STAGE_STATES[stages[0]]
    return _challenge_step(db, topic, session, user_reason, stage=stages[0], ordinal=0)
