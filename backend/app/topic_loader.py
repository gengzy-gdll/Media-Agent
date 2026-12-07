"""议题内容加载与校验。

议题结构对应 content/topics/README.md：情境描述、已知事实、待核实信息、
利益相关者、初始选项、挑战脚本和来源清单。校验失败会给出具体字段，
draft 议题不会出现在用户端（上线前人工审核门禁由 status 字段强制）。
"""

from __future__ import annotations

import json
from pathlib import Path

ALLOWED_STATUS = {"draft", "published", "offline"}
ALLOWED_DOMAINS = {"ai", "tech", "society", "daily"}
ALLOWED_SOURCE_TYPES = {"official", "news", "paper", "report", "opinion"}


class TopicValidationError(ValueError):
    pass


def _require(data: dict, key: str) -> None:
    if key not in data or data[key] in (None, ""):
        raise TopicValidationError(f"缺少必填字段：{key}")


def validate_topic_dict(data: dict) -> dict:
    """校验并规范化单个议题 JSON；返回规范化后的 dict。"""
    _require(data, "id")
    _require(data, "title")
    _require(data, "summary")
    _require(data, "context")
    if "question" in data and data["question"] is not None and not str(data["question"]).strip():
        raise TopicValidationError(f"议题 {data['id']} 的 question 若提供则不能为空白")
    _require(data, "options")
    topic_id = str(data["id"]).strip()
    if not topic_id.replace("-", "").replace("_", "").isalnum():
        raise TopicValidationError(f"议题 id 只能包含字母、数字、连字符：{topic_id}")

    domain = data.get("domain", "ai")
    if domain not in ALLOWED_DOMAINS:
        raise TopicValidationError(
            f"议题 {topic_id} 的 domain 必须是 {sorted(ALLOWED_DOMAINS)}，收到：{domain}"
        )

    status = data.get("status", "draft")
    if status not in ALLOWED_STATUS:
        raise TopicValidationError(f"议题 {topic_id} 的 status 必须是 {sorted(ALLOWED_STATUS)}")

    options = data.get("options") or []
    # v2 立场模型：只有支持/反对两种明确立场，不允许模棱两可选项
    if len(options) != 2 or {o.get("key") for o in options} != {"support", "oppose"}:
        raise TopicValidationError(
            f"议题 {topic_id} 的立场选项必须为且仅为 support（支持）与 oppose（反对）两项"
        )
    keys = []
    for o in options:
        if not o.get("key") or not o.get("label"):
            raise TopicValidationError(f"议题 {topic_id} 的选项缺少 key 或 label：{o}")
        keys.append(o["key"])
    if len(set(keys)) != len(keys):
        raise TopicValidationError(f"议题 {topic_id} 的选项 key 重复：{keys}")

    opposites = data.get("stance_opposites") or {}
    for k, v in opposites.items():
        if k not in keys:
            raise TopicValidationError(f"议题 {topic_id} stance_opposites 引用了不存在的选项：{k}")
        targets = v if isinstance(v, list) else [v]
        for t in targets:
            if t not in keys:
                raise TopicValidationError(
                    f"议题 {topic_id} stance_opposites['{k}'] 引用了不存在的选项：{t}"
                )

    script = data.get("challenge_script") or {}
    for phase in ("clarification", "counter", "condition", "recap", "debate"):
        items = script.get(phase)
        if items is not None and not isinstance(items, list):
            raise TopicValidationError(f"议题 {topic_id} challenge_script.{phase} 必须是列表")

    sources = data.get("sources") or []
    source_ids = []
    for s in sources:
        _require(s, "id")
        _require(s, "title")
        sid = str(s["id"]).strip()
        if sid in source_ids:
            raise TopicValidationError(f"议题 {topic_id} 的来源 id 重复：{sid}")
        source_ids.append(sid)
        if s.get("source_type") and s["source_type"] not in ALLOWED_SOURCE_TYPES:
            raise TopicValidationError(
                f"议题 {topic_id} 来源 {sid} 的 source_type 必须是 {sorted(ALLOWED_SOURCE_TYPES)}"
            )
        if not isinstance(s.get("verified", False), bool):
            raise TopicValidationError(f"议题 {topic_id} 来源 {sid} 的 verified 必须是布尔值")

    for f in data.get("facts") or []:
        if not f.get("text"):
            raise TopicValidationError(f"议题 {topic_id} 存在没有 text 的事实条目")
        for sid in f.get("source_ids") or []:
            if sid not in source_ids:
                raise TopicValidationError(
                    f"议题 {topic_id} 事实引用了不存在的来源 {sid}（请检查 sources）"
                )

    related = data.get("related_topic_ids") or []
    if topic_id in related:
        raise TopicValidationError(f"议题 {topic_id} 不能把自己列为相关议题")

    return {
        "id": topic_id,
        "title": str(data["title"]),
        "domain": domain,
        "summary": str(data["summary"]),
        "epigraph": str(data.get("epigraph", "")),
        "context": str(data["context"]),
        "question": str(data.get("question", "")).strip(),
        "facts": data.get("facts") or [],
        "opinions": data.get("opinions") or [],
        "hypotheses": data.get("hypotheses") or [],
        "stakeholders": data.get("stakeholders") or [],
        "options": options,
        "stance_opposites": opposites,
        "challenge_script": script,
        "related_topic_ids": related,
        "status": status,
        "version": int(data.get("version", 1)),
        "reviewer": str(data.get("reviewer", "")),
        "review_note": str(data.get("review_note", "")),
        "sources": [
            {
                "id": str(s["id"]).strip(),
                "title": str(s["title"]),
                "url": str(s.get("url", "")),
                "source_type": s.get("source_type", "news"),
                "verified": s.get("verified", False),
                "checked_at": str(s.get("checked_at", "")),
                "note": str(s.get("note", "")),
            }
            for s in sources
        ],
    }


def load_topic_files(content_dir: Path) -> list[dict]:
    """读取 content/topics/*/topic.json 并校验；返回规范化列表。"""
    results = []
    if not content_dir.exists():
        return results
    for topic_dir in sorted(content_dir.iterdir()):
        if not topic_dir.is_dir():
            continue
        topic_file = topic_dir / "topic.json"
        if not topic_file.exists():
            continue
        try:
            data = json.loads(topic_file.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise TopicValidationError(f"议题文件 {topic_file} 不是合法 JSON：{exc}") from exc
        normalized = validate_topic_dict(data)
        normalized["_dir"] = str(topic_dir)
        results.append(normalized)
    return results
