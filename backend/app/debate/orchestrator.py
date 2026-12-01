"""Agent 编排器：状态机由后端规则执行，Agent 不直接决定状态。

状态流转（docs/ARCHITECTURE.md）：
  initial_judgment -> [reason_clarification] -> counter_argument
  -> [condition_change] -> rejudgment -> feedback -> done

约束由程序强制执行：
- 反方挑战轮数上限（默认 3，1–5 由用户控制），澄清阶段仅 1 问 1 答；
- 任何阶段用户都可以退出讨论 / 暂不判断 / 降低强度；
- 模型失败或输出违规时，明确标注降级。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlalchemy.orm import Session as DBSession

from .. import config, guardrails, llm
from ..models import Message, Source, Topic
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


def _model_reply(system: str, text: str, history: list[dict], *,
                 max_tokens: int = config.MAX_AGENT_CHARS_SESSION * 2,
                 debug_stage: str | None = None, keep_initial: bool = False) -> str:
    return llm.chat(system=system, user_content=guardrails.wrap_untrusted(text),
                    history=prompts.history_to_llm(history, keep_initial=keep_initial),
                    max_tokens=max_tokens, debug_stage=debug_stage)


def _log_degraded(stage: str, reason: str, raw: str | None = None) -> None:
    logger.warning("Challenge Agent degraded stage=%s reason=%s", stage, reason)
    if raw is not None and config.LLM_LOG_REJECTED_REPLY:
        logger.warning("Challenge Agent rejected reply stage=%s preview=%r", stage, llm.safe_log_value(raw, 500))


def _challenge_step(db, topic, session, text, *, opening=False, condition=False) -> AgentStep:
    history = session_history(db, session.id)
    current = session.initial_stance
    for message in reversed(history):
        if message.get("user_stance"):
            current = message["user_stance"]
            break
    opponent = opposite_stance(topic, current)
    stage = "opening" if opening else "condition_change" if condition else "counter_argument"
    raw = None
    reason = "model_disabled"
    if config.LLM_ENABLED:
        user_label = stance_label(topic, current)
        sources = db.query(Source).filter_by(topic_id=topic.id).all()
        material, _ = prompts.challenge_material(topic, sources)
        system = prompts.challenge_prompt(material, session.intensity, opening, condition, not text.strip())
        system += (
            f"\n用户立场：{current}（{user_label}）。"
            f"反方立场：{opponent}（{stance_label(topic, opponent)}）。"
            "反方先针对用户实际主张的做法写 reply、position 和 challenge，再用用户立场写 reply_branches。"
        )
        if not opening:
            for stance in ("support", "oppose"):
                system += (
                    f" 用户明确改为 {stance} 时，你必须站 {opposite_stance(topic, stance)}，"
                    "正文和快捷回应都按双方的新站位及实际政策分歧生成。"
                )
        reason = "invalid_model_response"
        try:
            max_tokens = config.MAX_AGENT_CHARS_SESSION * 2 if opening and not text.strip() else 3000
            raw = _model_reply(system, text, history, max_tokens=max_tokens, debug_stage=stage, keep_initial=True)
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
                valid_phase = (phase is None if not opening else
                               clarify or (phase == "counter_argument" and bool(text.strip())))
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
                    (turn.get("agent_stance") != opponent, "stance_mismatch"),
                )
                reason = ",".join(label for failed, label in failures if failed)
                if not reason:
                    if clarify:
                        turn.pop("reply_branches", None)
                    turn["user_stance"] = current
                    if opening and not clarify:
                        session.state = "counter_argument"
                        session.rounds_used = 1
                    return AgentStep(challenge_turn.turn_content(turn), False, turn=turn)
        except llm.LLMError as exc:
            reason = str(exc)
        except ValueError:
            pass
    _log_degraded(stage, reason, raw)
    if opening:
        script = _script_message(topic, "clarification", 0)
        return AgentStep(script or "你的判断主要依据什么？", True)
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
        history.append({"role": message.role, "content": content, "state": message.state,
                        "user_stance": turn.get("user_stance") if turn else None})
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
    if session.state not in CHAT_STATES:
        raise ValueError(f"状态 {session.state} 不接受自由发言")

    if session.state == "condition_change" or session.rounds_used >= session.max_rounds:
        session.state = "rejudgment"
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
        return AgentStep(_script_message(topic, "recap", 0) or END_DISCUSSION_NOTE, True)

    session.rounds_used += 1
    condition = session.rounds_used > 1 and session.rounds_used == session.max_rounds
    session.state = "condition_change" if condition else "counter_argument"
    return _challenge_step(db, topic, session, user_text, condition=condition)


def clarification_step(db: DBSession, topic: Topic, session, user_reason: str) -> AgentStep:
    return _challenge_step(db, topic, session, user_reason, opening=True)
