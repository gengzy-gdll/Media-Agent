"""Agent 编排器：状态机由后端规则执行，Agent 不直接决定状态。

状态流转（docs/ARCHITECTURE.md）：
  initial_judgment -> reason_clarification -> counter_argument(1..N 轮)
  -> condition_change -> rejudgment -> feedback -> done

约束由程序强制执行：
- 反方挑战轮数上限（默认 3，1–5 由用户控制），澄清阶段仅 1 问 1 答；
- 任何阶段用户都可以退出讨论 / 暂不判断 / 降低强度；
- 模型失败或输出违规时，切换为议题自带挑战脚本（降级模式），状态不被重复写入。
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.orm import Session as DBSession

from .. import config, guardrails, llm
from ..models import Message, Topic
from . import challenge_turn, prompts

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
        if o.get("key") not in (stance, "undecided"):
            return o.get("key")
    return stance


def clamp_rounds(value: int | None, default: int = config.DEFAULT_CHALLENGE_ROUNDS) -> int:
    if value is None:
        return default
    return max(config.MIN_CHALLENGE_ROUNDS, min(config.MAX_CHALLENGE_ROUNDS, int(value)))


def clamp_intensity(value: str | None, default: str = "balanced") -> str:
    return value if value in config.INTENSITIES else default


def _script_message(topic: Topic, phase: str, index: int) -> str | None:
    scripts = (topic.challenge_script or {}).get(phase) or []
    if not scripts:
        return None
    return scripts[index % len(scripts)]


def _generate_with_fallback(
    system_prompt: str,
    llm_user_content: str,
    history: list[dict],
    topic: Topic,
    script_phase: str,
    script_index: int,
    max_chars: int,
    initial_stance: str = "",
) -> AgentStep:
    """调用模型；失败或输出违规时回退到议题脚本。"""
    note = None
    structured = script_phase in ("clarification", "counter", "condition")
    if structured:
        system_prompt += prompts.challenge_turn_format()
        llm_user_content = f"用户在原议题中的初始立场：{initial_stance}\n{llm_user_content}"
    if config.LLM_ENABLED:
        try:
            raw = llm.chat(
                system=system_prompt,
                user_content=llm_user_content,
                history=history,
                max_tokens=max_chars * 2,
            )
            if structured:
                turn = challenge_turn.parse_turn(raw, max_chars, require_position=script_phase != "clarification")
                if turn:
                    return AgentStep(content=challenge_turn.turn_content(turn), degraded=False, turn=turn)
            elif guardrails.check_agent_output(raw, max_chars)[0]:
                return AgentStep(content=raw.strip(), degraded=False)
            note = llm.summarize_error(llm.LLMError("guardrail_blocked"))
        except llm.LLMError as exc:
            note = llm.summarize_error(exc)
    fallback = _script_message(topic, script_phase, script_index)
    if fallback:
        return AgentStep(content=fallback, degraded=True, note=note)
    return AgentStep(content=guardrails.SAFETY_FALLBACK, degraded=True, note="缺少预设脚本")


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
        history.append({"role": message.role, "content": content})
    return history


def message_turn(message: Message) -> challenge_turn.ChallengeTurn | None:
    if message.role == "agent" and message.state in CHAT_STATES:
        return challenge_turn.read_turn(message.content)
    return None


def step_after_user_message(
    db: DBSession,
    topic: Topic,
    session,
    user_text: str,
) -> AgentStep:
    """根据当前状态生成下一条 Agent 消息，并推进状态。

    调用方负责：先保存用户消息，再调用本函数，最后保存 Agent 消息与状态。
    """
    history = session_history(db, session.id)
    wrapped = guardrails.wrap_untrusted(user_text)

    if session.state == "reason_clarification":
        session.state = "counter_argument"
        session.rounds_used = 1
        step = _generate_with_fallback(
            prompts.counter_prompt(topic, session.intensity, 1, session.max_rounds),
            wrapped,
            prompts.history_to_llm(history),
            topic,
            "counter",
            0,
            config.MAX_AGENT_CHARS_SESSION,
            stance_label(topic, session.initial_stance),
        )
        return step

    if session.state == "counter_argument":
        session.rounds_used += 1
        if session.rounds_used >= session.max_rounds:
            session.state = "condition_change"
            step = _generate_with_fallback(
                prompts.condition_prompt(topic),
                wrapped,
                prompts.history_to_llm(history),
                topic,
                "condition",
                session.rounds_used,
                config.MAX_AGENT_CHARS_SESSION,
                stance_label(topic, session.initial_stance),
            )
        else:
            step = _generate_with_fallback(
                prompts.counter_prompt(
                    topic, session.intensity, session.rounds_used, session.max_rounds
                ),
                wrapped,
                prompts.history_to_llm(history),
                topic,
                "counter",
                session.rounds_used - 1,
                config.MAX_AGENT_CHARS_SESSION,
                stance_label(topic, session.initial_stance),
            )
        return step

    if session.state == "condition_change":
        session.state = "rejudgment"
        step = _generate_with_fallback(
            prompts.recap_prompt(topic),
            wrapped,
            prompts.history_to_llm(history),
            topic,
            "recap",
            0,
            config.MAX_AGENT_CHARS_SESSION,
        )
        return step

    raise ValueError(f"状态 {session.state} 不接受自由发言")


def clarification_step(db: DBSession, topic: Topic, session, user_reason: str) -> AgentStep:
    """初始判断之后的第一条 Agent 消息：复述理由并提出一个澄清问题。"""
    wrapped = guardrails.wrap_untrusted(user_reason or "（用户没有填写理由）")
    return _generate_with_fallback(
        prompts.clarification_prompt(topic),
        wrapped,
        [],
        topic,
        "clarification",
        0,
        config.MAX_AGENT_CHARS_SESSION,
        stance_label(topic, session.initial_stance),
    )
