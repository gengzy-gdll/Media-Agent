"""Structured replies for the interactive judgment stages."""

import json
from typing import NotRequired, TypedDict

from .. import config, guardrails


class ChallengeTurn(TypedDict):
    reply: str
    position: str
    challenge: str
    options: list[str]
    opening: NotRequired[str]
    stance_change: NotRequired[dict]
    agent_stance: NotRequired[str]
    user_stance: NotRequired[str]


_PREFIX = "@challenge-turn:v1\n"


def parse_turn(raw: str, max_chars: int, *, require_position: bool) -> ChallengeTurn | None:
    raw = raw.strip()
    if len(raw) > max_chars * 12:
        return None
    if raw.startswith("```json\n") and raw.endswith("\n```"):
        raw = raw[len("```json\n"):-len("\n```")]
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None
    reply, position, challenge = (data.get(key) for key in ("reply", "position", "challenge"))
    options = data.get("options")
    if not all(isinstance(value, str) for value in (reply, position, challenge)):
        return None
    if not isinstance(options, list) or len(options) != 3 or not all(isinstance(option, str) for option in options):
        return None
    reply, position, challenge = reply.strip(), position.strip(), challenge.strip()
    options = [option.strip() for option in options]
    if not challenge or (require_position and not (reply and position)):
        return None
    if not all(options) or len(set(options)) != 3 or "其他" in options:
        return None
    turn = ChallengeTurn(reply=reply, position=position, challenge=challenge, options=options)
    content = turn_content(turn)
    if not guardrails.check_agent_output(content, max_chars)[0]:
        return None
    for option in options:
        if len(option) > 60 or not guardrails.check_agent_output(option, 60)[0]:
            return None
    if any(guardrails.CONTROL_CHARS.search(value) for value in (content, *options)):
        return None
    for key in ('opening', 'stance_change', 'agent_stance', 'user_stance'):
        if key in data:
            turn[key] = data[key]
    return turn


def turn_content(turn: ChallengeTurn) -> str:
    return "\n\n".join(text for text in (turn["reply"], turn["position"], turn["challenge"]) if text)


def encode_turn(turn: ChallengeTurn) -> str:
    return _PREFIX + json.dumps(turn, ensure_ascii=False)


def read_turn(content: str) -> ChallengeTurn | None:
    if content.startswith(_PREFIX):
        return parse_turn(content[len(_PREFIX):], config.MAX_AGENT_CHARS_SESSION, require_position=False)
    return None
