"""Generate a reply for the Agent participant in a debate."""

from .. import config, guardrails, llm
from ..models import Debate, DebateParticipant, Topic
from . import prompts


def generate_reply(
    topic: Topic,
    debate: Debate,
    agent: DebateParticipant,
    history: list[dict],
    user_text: str,
    round_no: int,
) -> tuple[str, bool, str | None]:
    """人机辩论中 Agent 的回复；失败或违规时回退脚本。"""
    stance_label = agent.stance
    for o in topic.options or []:
        if o.get("key") == agent.stance:
            stance_label = o.get("label", agent.stance)
            break
    wrapped = guardrails.wrap_untrusted(user_text)
    if config.LLM_ENABLED:
        try:
            raw = llm.chat(
                system=prompts.debate_prompt(
                    topic, stance_label, debate.intensity, round_no, debate.max_rounds
                ),
                user_content=wrapped,
                history=prompts.history_to_llm(history, limit=6),
                max_tokens=config.MAX_AGENT_CHARS_DEBATE * 2,
            )
            ok, _reason = guardrails.check_agent_output(raw, config.MAX_AGENT_CHARS_DEBATE)
            if ok:
                return raw.strip(), False, None
            note = llm.summarize_error(llm.LLMError("guardrail_blocked"))
        except llm.LLMError as exc:
            note = llm.summarize_error(exc)
    else:
        note = "未配置模型服务，已切换为预设内容（降级模式）"
    groups = sorted(
        (
            g
            for g in (topic.challenge_groups or [])
            if g.get("stage") == "counter_argument"
            and (not g.get("target_option_ids") or agent.stance in g["target_option_ids"])
        ),
        key=lambda g: (g.get("sequence", 0), g.get("group_key", "")),
    )
    if groups:
        group = groups[(round_no - 1) % len(groups)]
        variants = {v.get("intensity"): v.get("text", "") for v in group.get("variants") or []}
        body = variants.get(2) or next(iter(variants.values()), "")
        if body:
            return f"{group.get('bridge') or ''}{body}", True, note
    return "（本轮没有预设内容可用，请继续你的观点或结束辩论。）", True, note
