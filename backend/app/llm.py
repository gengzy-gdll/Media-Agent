"""模型 API 客户端（OpenAI 兼容 /chat/completions）。

失败降级策略（docs/ARCHITECTURE.md）：
- 未配置密钥：直接抛 LLMError，由编排器切换为议题预设脚本（降级模式）。
- 超时 / 网络错误：重试 LLM_MAX_RETRIES 次，仍失败则抛 LLMError，提示用户稍后重试，
  且不重复写入会话状态。
- 日志与异常信息中绝不包含 API 密钥。
"""

from __future__ import annotations

import httpx

from . import config


class LLMError(Exception):
    pass


def _endpoint() -> str:
    base = config.MODEL_BASE_URL.rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    return f"{base}/chat/completions"


def chat(
    system: str,
    user_content: str,
    history: list[dict] | None = None,
    temperature: float = 0.6,
    max_tokens: int = 500,
) -> str:
    """调用一次模型，返回纯文本回复。失败抛 LLMError。"""
    if not config.LLM_ENABLED:
        raise LLMError("model_disabled")

    messages: list[dict] = [{"role": "system", "content": system}]
    if history:
        messages.extend(history)
    messages.append({"role": "user", "content": user_content})

    payload = {
        "model": config.MODEL_NAME,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": False,
    }
    headers = {
        "Authorization": f"Bearer {config.MODEL_API_KEY}",
        "Content-Type": "application/json",
    }

    attempts = config.LLM_MAX_RETRIES + 1
    last_error = "unknown"
    for _ in range(attempts):
        try:
            with httpx.Client(timeout=config.LLM_TIMEOUT_SECONDS) as client:
                resp = client.post(_endpoint(), json=payload, headers=headers)
            if resp.status_code >= 400:
                last_error = f"model_http_{resp.status_code}"
                continue
            data = resp.json()
            choices = data.get("choices") or []
            if not choices:
                last_error = "model_empty_response"
                continue
            content = (choices[0].get("message") or {}).get("content") or ""
            return content.strip()
        except (httpx.TimeoutException, httpx.HTTPError) as exc:  # 网络/超时：可重试
            last_error = f"model_network_error:{type(exc).__name__}"
            continue
        except ValueError:
            last_error = "model_bad_json"
            continue
    raise LLMError(last_error)


def summarize_error(exc: LLMError) -> str:
    """转成可对用户展示、且不泄露内部细节的原因。"""
    text = str(exc)
    if text == "model_disabled":
        return "未配置模型服务，已切换为预设内容（降级模式）"
    if text.startswith("model_network_error") or "timeout" in text:
        return "模型暂时不可用，已使用预设内容（稍后重试可恢复智能回复）"
    return "模型返回异常，已使用预设内容"
