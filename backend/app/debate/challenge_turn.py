"""Structured replies for the interactive judgment stages."""

import json
from typing import Literal, NotRequired, TypedDict

from .. import config, guardrails


class ReplyBranch(TypedDict):
    claim: str
    reasons: list[str]


ReasoningTask = Literal["clarify", "challenge_reason", "change_condition", "seek_evidence", "recap"]


class ChangedCondition(TypedDict):
    before: str
    after: str


class ChallengeTurn(TypedDict):
    reply: str
    position: str
    challenge: str
    options: list[str]
    reply_branches: NotRequired[list[ReplyBranch]]
    task: NotRequired[ReasoningTask]
    evidence_ids: NotRequired[list[str]]
    changed_condition: NotRequired[ChangedCondition]
    source_titles: NotRequired[list[str]]
    stance_change: NotRequired[dict]
    agent_stance: NotRequired[str]
    user_stance: NotRequired[str]


_PREFIX = "@challenge-turn:v1\n"
_REASON_KEYS = ("criterion", "mechanism", "condition", "tradeoff", "objection")


def _valid_suggestion(text: str) -> bool:
    return (text != "其他" and len(text) <= 60
            and guardrails.check_agent_output(text, 60)[0]
            and not guardrails.CONTROL_CHARS.search(text))


def _reply_branches(value: object) -> list[ReplyBranch] | None:
    if not isinstance(value, list) or len(value) < 3:
        return None
    branches: list[ReplyBranch] = []
    for item in value[:3]:
        if not isinstance(item, dict):
            return None
        claim, reasons = item.get("claim"), item.get("reasons")
        if isinstance(reasons, dict) and reasons.keys() == set(_REASON_KEYS):
            reasons = [reasons[key] for key in _REASON_KEYS]
        if not isinstance(claim, str) or not isinstance(reasons, list) or len(reasons) != 5:
            return None
        if not all(isinstance(reason, str) for reason in reasons):
            return None
        claim = claim.strip()
        reasons = [reason.strip() for reason in reasons]
        if len(set(reasons)) != 5 or not all(map(_valid_suggestion, [claim, *reasons])):
            return None
        branches.append(ReplyBranch(claim=claim, reasons=reasons))
    return branches if len({branch["claim"] for branch in branches}) == 3 else None


def parse_turn(raw: str, max_chars: int, *, require_position: bool) -> ChallengeTurn | None:
    turn, _ = parse_turn_with_reason(raw, max_chars, require_position=require_position)
    return turn


def parse_turn_with_reason(
    raw: str, max_chars: int, *, require_position: bool, stored: bool = False
) -> tuple[ChallengeTurn | None, str | None]:
    raw = raw.strip()
    # Allow the larger structured payload, including JSON-escaped Chinese text.
    if len(raw) > max_chars * 32:
        return None, "reply_too_long"
    if raw.startswith("```json\n") and raw.endswith("\n```"):
        raw = raw[len("```json\n"):-len("\n```")]
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return None, "invalid_json"
    if not isinstance(data, dict):
        return None, "invalid_json_object"
    reply, position, challenge = (data.get(key) for key in ("reply", "position", "challenge"))
    task = data.get("task")
    uses_options = task is None or task == "clarify"
    options = data.get("options", []) if uses_options and "reply_branches" not in data else []
    if not all(isinstance(value, str) for value in (reply, position, challenge)):
        return None, "invalid_reply_fields"
    if not isinstance(options, list) or len(options) not in (0, 3) or not all(isinstance(option, str) for option in options):
        return None, "invalid_option_fields"
    reply, position, challenge = reply.strip(), position.strip(), challenge.strip()
    options = [option.strip() for option in options]
    if (not challenge and task != "recap") or (require_position and not (reply and position)):
        return None, "missing_reply_fields"
    if options and (not all(options) or len(set(options)) != 3 or "其他" in options):
        return None, "invalid_options"
    turn = ChallengeTurn(reply=reply, position=position, challenge=challenge, options=options)
    content = turn_content(turn)
    if not guardrails.check_agent_output(content, max_chars)[0]:
        return None, "reply_guardrail_rejected"
    for option in options:
        if len(option) > 60 or not guardrails.check_agent_output(option, 60)[0]:
            return None, "option_guardrail_rejected"
    if any(guardrails.CONTROL_CHARS.search(value) for value in (content, *options)):
        return None, "control_characters"
    if task in (None, "challenge_reason", "change_condition"):
        branches = _reply_branches(data.get("reply_branches"))
        if branches is not None:
            turn["reply_branches"] = branches
    for key in ("stance_change", "agent_stance", "user_stance", "task", "evidence_ids"):
        if key in data:
            turn[key] = data[key]
    if "changed_condition" in data:
        condition = data["changed_condition"]
        if (not isinstance(condition, dict) or set(condition) != {"before", "after"}
                or not all(isinstance(value, str) for value in condition.values())):
            return None, "invalid_changed_condition"
        turn["changed_condition"] = ChangedCondition(before=condition["before"].strip(),
                                                      after=condition["after"].strip())
    titles = data.get("source_titles")
    if stored and isinstance(titles, list) and all(isinstance(title, str) for title in titles):
        turn["source_titles"] = titles
    return turn, None


def validate_reasoning_turn(
    turn: ChallengeTurn, *, allowed_tasks: tuple[ReasoningTask, ...], evidence_sources: dict[str, list[str]]
) -> str | None:
    task = turn.get("task")
    if task not in allowed_tasks:
        return "invalid_reasoning_task"
    ids = turn.get("evidence_ids")
    if (not isinstance(ids, list) or len(ids) > 2
            or not all(isinstance(item, str) and item in evidence_sources for item in ids)
            or len(set(ids)) != len(ids)):
        return "invalid_evidence_ids"
    condition = turn.get("changed_condition")
    if task == "change_condition":
        if not condition or not all(condition.values()) or condition["before"] == condition["after"]:
            return "invalid_changed_condition"
        content = turn_content(turn)
        if (not guardrails.check_agent_output(content, config.MAX_AGENT_CHARS_SESSION)[0]
                or guardrails.CONTROL_CHARS.search(content)):
            return "condition_guardrail_rejected"
    elif condition is not None:
        return "unexpected_changed_condition"

    reply, position, challenge = (turn[key] for key in ("reply", "position", "challenge"))
    expected_body = {
        "clarify": (False, False, True),
        "challenge_reason": (True, True, True),
        "change_condition": (True, True, True),
        "seek_evidence": (True, False, True),
        "recap": (True, False, False),
    }
    if (bool(reply), bool(position), bool(challenge)) != expected_body[task]:
        return "invalid_reply_body"
    question_text = reply + position + "".join(condition.values() if condition else ())
    if "?" in question_text or "？" in question_text:
        return "question_outside_challenge"
    if challenge.count("?") + challenge.count("？") != int(task != "recap"):
        return "invalid_question_count"
    return None


def turn_content(turn: ChallengeTurn) -> str:
    paragraphs = [turn["reply"], turn["position"]]
    if condition := turn.get("changed_condition"):
        paragraphs.append(f"本轮假设：{condition['before']} → {condition['after']}")
    paragraphs.append(turn["challenge"])
    if titles := turn.get("source_titles"):
        paragraphs.append("材料依据：" + "、".join(titles))
    return "\n\n".join(filter(None, paragraphs))


def encode_turn(turn: ChallengeTurn) -> str:
    return _PREFIX + json.dumps(turn, ensure_ascii=False)


def read_turn(content: str) -> ChallengeTurn | None:
    if content.startswith(_PREFIX):
        turn, _ = parse_turn_with_reason(content[len(_PREFIX):], config.MAX_AGENT_CHARS_SESSION,
                                         require_position=False, stored=True)
        return turn
    return None
