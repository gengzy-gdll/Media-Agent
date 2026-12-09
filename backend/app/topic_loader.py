"""议题内容加载与校验（契约 v1：claim 级核验 + 挑战分组）。

议题结构（content/topics/*/topic.json，平铺）：
  {schema_version, id, title, domain, summary, context, judgment_prompt,
   stakeholders, options, claims, challenge_groups, consideration_dimensions,
   feedback_note, related_reading, related_topic_ids, status, version,
   reviewer, review_note, sources}

伦理硬约束（由校验强制执行）：
- 每条 claim 单独标注核验状态；导入阶段事实只允许 pending / disputed / unverifiable，
  “verified”只能由人工审核人在发布时写入（allow_verified=True）；
- opinion 必须有 holder，assumption 必须有 basis；
- disputed 必须有至少两个来源或一条争议说明；
- 挑战素材按分组预先写死，bridge 原样使用，强度只允许 1 / 2；
- 每个立场选项都必须有足够的澄清 / 反方 / 条件变化素材（E4 覆盖）。

旧版 schema（facts/opinions/hypotheses + challenge_script）仍可读入：会转换为 claims
与 challenge_groups，保证历史议题与管理端表单不中断。
"""

from __future__ import annotations

import json
from pathlib import Path

ALLOWED_STATUS = {"draft", "published", "offline"}
ALLOWED_DOMAINS = {"ai", "tech", "society", "daily"}
ALLOWED_SOURCE_TYPES = {"official", "news", "paper", "report", "opinion"}

CLAIM_KINDS = {"fact", "opinion", "assumption"}
VERIFICATIONS = {"verified", "pending", "disputed", "unverifiable", "not_applicable"}
IMPORT_FACT_VERIFICATIONS = {"pending", "disputed", "unverifiable"}
CHECK_LEVELS = {"link_only", "metadata_checked", "quote_checked"}

STAGES = {"clarification", "counter_argument", "condition_change"}
VARIANT_INTENSITIES = {1, 2}
BRIDGE_MAX_CHARS = 150

UNDECIDED_OPTION = {"key": "undecided", "id": "undecided", "label": "暂不判断", "kind": "defer"}

# E4 覆盖要求：每个立场至少 1 澄清 / 2 反方 / 2 条件；暂不判断至少 2 澄清 / 2 条件
E4_MIN = {
    "clarification": 1,
    "counter_argument": 2,
    "condition_change": 2,
}
E4_MIN_DEFER = {
    "clarification": 2,
    "condition_change": 2,
}


class TopicValidationError(ValueError):
    pass


def _require(data: dict, key: str) -> None:
    if key not in data or data[key] in (None, ""):
        raise TopicValidationError(f"缺少必填字段：{key}")


def _option_key(o: dict) -> str:
    return str(o.get("id") or o.get("key") or "").strip()


def _normalize_options(topic_id: str, raw_options: list) -> list[dict]:
    """选项统一为 {key,id,label,kind}（同时保留 key 与 id，兼容旧前端）。"""
    if not raw_options:
        raise TopicValidationError(f"议题 {topic_id} 的 options 不能为空")
    options, keys = [], []
    for o in raw_options:
        key = _option_key(o)
        if not key or not o.get("label"):
            raise TopicValidationError(f"议题 {topic_id} 的选项缺少 id 或 label：{o}")
        kind = o.get("kind", "stance")
        if kind not in ("stance", "defer"):
            raise TopicValidationError(f"议题 {topic_id} 选项 {key} 的 kind 必须是 stance 或 defer")
        if key in keys:
            raise TopicValidationError(f"议题 {topic_id} 的选项 id 重复：{key}")
        keys.append(key)
        options.append(
            {"key": key, "id": key, "label": str(o["label"]), "kind": kind}
        )
    stances = [o["key"] for o in options if o["kind"] == "stance"]
    if len(stances) < 2:
        raise TopicValidationError(f"议题 {topic_id} 至少需要两个立场选项（kind=stance）")
    # 暂不判断由后端统一追加，内容侧不得自行写入
    if "undecided" in keys:
        raise TopicValidationError(f"议题 {topic_id} 不要写入 undecided 选项，后端会自动追加")
    options.append(dict(UNDECIDED_OPTION))
    return options


def _legacy_claims(data: dict) -> list[dict]:
    """旧 schema → claims（事实一律 pending，等待人工审核）。"""
    claims: list[dict] = []
    for i, f in enumerate(data.get("facts") or []):
        claims.append(
            {
                "id": f"fact-{i + 1}",
                "kind": "fact",
                "label": f.get("label", ""),
                "text": f.get("text", ""),
                "verification": "pending",
                "is_key": bool(f.get("is_key", False)),
                "verification_note": "",
                "check_level": "",
                "dispute_note": "",
                "source_refs": [{"source_id": sid, "locator": ""} for sid in f.get("source_ids") or []],
            }
        )
    for i, o in enumerate(data.get("opinions") or []):
        claims.append(
            {
                "id": f"opinion-{i + 1}",
                "kind": "opinion",
                "label": o.get("label", ""),
                "text": o.get("text", ""),
                "verification": "not_applicable",
                "is_key": bool(o.get("is_key", False)),
                "holder": o.get("holder") or o.get("label", ""),
                "source_refs": [],
            }
        )
    for i, h in enumerate(data.get("hypotheses") or []):
        claims.append(
            {
                "id": f"assumption-{i + 1}",
                "kind": "assumption",
                "label": h.get("label", ""),
                "text": h.get("text", ""),
                "verification": "not_applicable",
                "is_key": bool(h.get("is_key", False)),
                "basis": h.get("basis") or h.get("note", ""),
                "source_refs": [],
            }
        )
    return claims


def _validate_claims(topic_id: str, claims: list, source_ids: list[str], *, allow_verified: bool,
                     required: bool = True) -> list[dict]:
    if not isinstance(claims, list) or (required and not claims):
        raise TopicValidationError(f"议题 {topic_id} 至少需要一条 claim")
    out, ids = [], []
    for c in claims:
        cid = str(c.get("id", "")).strip()
        if not cid:
            raise TopicValidationError(f"议题 {topic_id} 存在没有 id 的 claim")
        if cid in ids:
            raise TopicValidationError(f"议题 {topic_id} 的 claim id 重复：{cid}")
        ids.append(cid)
        kind = c.get("kind")
        if kind not in CLAIM_KINDS:
            raise TopicValidationError(f"议题 {topic_id} claim {cid} 的 kind 必须是 {sorted(CLAIM_KINDS)}")
        if not str(c.get("text", "")).strip():
            raise TopicValidationError(f"议题 {topic_id} claim {cid} 缺少 text")
        verification = c.get("verification", "not_applicable")
        if verification not in VERIFICATIONS:
            raise TopicValidationError(
                f"议题 {topic_id} claim {cid} 的 verification 必须是 {sorted(VERIFICATIONS)}"
            )
        if kind == "fact":
            if verification not in IMPORT_FACT_VERIFICATIONS and not (
                allow_verified and verification == "verified"
            ):
                raise TopicValidationError(
                    f"议题 {topic_id} claim {cid}：事实导入时只允许 pending / disputed / unverifiable，"
                    "verified 只能由人工审核人在发布时写入"
                )
        elif verification != "not_applicable":
            raise TopicValidationError(
                f"议题 {topic_id} claim {cid}：{kind} 的 verification 只能是 not_applicable"
            )
        if kind == "opinion" and not str(c.get("holder", "")).strip():
            raise TopicValidationError(f"议题 {topic_id} claim {cid}：opinion 必须写明 holder（持方）")
        if kind == "assumption" and not str(c.get("basis", "")).strip():
            raise TopicValidationError(f"议题 {topic_id} claim {cid}：assumption 必须写明 basis（依据）")

        refs = c.get("source_refs") or []
        if not isinstance(refs, list):
            raise TopicValidationError(f"议题 {topic_id} claim {cid} 的 source_refs 必须是列表")
        clean_refs = []
        for ref in refs:
            sid = str((ref or {}).get("source_id", "")).strip()
            if sid not in source_ids:
                raise TopicValidationError(
                    f"议题 {topic_id} claim {cid} 引用了不存在的来源 {sid}（请检查 sources）"
                )
            clean_refs.append({"source_id": sid, "locator": str((ref or {}).get("locator", ""))})
        if verification == "disputed" and len(clean_refs) < 2 and not str(c.get("dispute_note", "")).strip():
            raise TopicValidationError(
                f"议题 {topic_id} claim {cid}：disputed 需要至少两个来源或一条 dispute_note"
            )
        check_level = c.get("check_level", "")
        if check_level and check_level not in CHECK_LEVELS:
            raise TopicValidationError(
                f"议题 {topic_id} claim {cid} 的 check_level 必须是 {sorted(CHECK_LEVELS)}"
            )
        out.append(
            {
                "id": cid,
                "kind": kind,
                "label": str(c.get("label", "")),
                "text": str(c["text"]),
                "verification": verification,
                "is_key": bool(c.get("is_key", False)),
                "verification_note": str(c.get("verification_note", "")),
                "dispute_note": str(c.get("dispute_note", "")),
                "check_level": check_level,
                "holder": str(c.get("holder", "")),
                "basis": str(c.get("basis", "")),
                "source_refs": clean_refs,
            }
        )
    return out


def _validate_groups(
    topic_id: str,
    groups: list,
    claim_ids: list[str],
    source_ids: list[str],
    stance_ids: list[str],
) -> list[dict]:
    if not isinstance(groups, list) or not groups:
        raise TopicValidationError(f"议题 {topic_id} 至少需要一个 challenge_groups 分组")
    out, keys = [], []
    for g in groups:
        gk = str(g.get("group_key", "")).strip()
        if not gk:
            raise TopicValidationError(f"议题 {topic_id} 存在没有 group_key 的挑战分组")
        if gk in keys:
            raise TopicValidationError(f"议题 {topic_id} 的 group_key 重复：{gk}")
        keys.append(gk)
        stage = g.get("stage")
        if stage not in STAGES:
            raise TopicValidationError(f"议题 {topic_id} 分组 {gk} 的 stage 必须是 {sorted(STAGES)}")
        bridge = str(g.get("bridge", ""))
        if len(bridge) > BRIDGE_MAX_CHARS:
            raise TopicValidationError(
                f"议题 {topic_id} 分组 {gk} 的 bridge 超过 {BRIDGE_MAX_CHARS} 字"
            )
        targets = g.get("target_option_ids") or []
        if not isinstance(targets, list):
            raise TopicValidationError(f"议题 {topic_id} 分组 {gk} 的 target_option_ids 必须是列表")
        for t in targets:
            if t not in stance_ids and t != "undecided":
                raise TopicValidationError(f"议题 {topic_id} 分组 {gk} 引用了不存在的选项：{t}")
        if stage == "counter_argument":
            if not targets:
                raise TopicValidationError(
                    f"议题 {topic_id} 分组 {gk}：counter_argument 必须指定 target_option_ids"
                )
            if any(t not in stance_ids for t in targets):
                raise TopicValidationError(
                    f"议题 {topic_id} 分组 {gk}：counter_argument 的 target_option_ids 只能包含立场选项"
                )
        for cid in g.get("claim_ids") or []:
            if cid not in claim_ids:
                raise TopicValidationError(f"议题 {topic_id} 分组 {gk} 引用了不存在的 claim：{cid}")
        for sid in g.get("source_ids") or []:
            if sid not in source_ids:
                raise TopicValidationError(f"议题 {topic_id} 分组 {gk} 引用了不存在的来源：{sid}")

        variants = g.get("variants") or []
        if not isinstance(variants, list):
            raise TopicValidationError(f"议题 {topic_id} 分组 {gk} 的 variants 必须是列表")
        seen_levels = set()
        clean_variants = []
        for v in variants:
            level = (v or {}).get("intensity")
            if level not in VARIANT_INTENSITIES:
                raise TopicValidationError(
                    f"议题 {topic_id} 分组 {gk} 的 intensity 只能是 1 或 2，收到：{level}"
                )
            text = str((v or {}).get("text", "")).strip()
            if not text:
                raise TopicValidationError(f"议题 {topic_id} 分组 {gk} 的 intensity={level} 缺少 text")
            seen_levels.add(level)
            clean_variants.append({"intensity": level, "text": text})
        if seen_levels != VARIANT_INTENSITIES:
            raise TopicValidationError(f"议题 {topic_id} 分组 {gk} 必须同时提供 intensity 1 与 2")
        out.append(
            {
                "group_key": gk,
                "stage": stage,
                "sequence": int(g.get("sequence", 0)),
                "bridge": bridge,
                "target_option_ids": list(targets),
                "claim_ids": list(g.get("claim_ids") or []),
                "source_ids": list(g.get("source_ids") or []),
                "variants": clean_variants,
            }
        )
    return out


def _check_coverage(topic_id: str, groups: list[dict], options: list[dict]) -> None:
    """E4：每个立场都备齐素材；暂不判断只需澄清与条件变化。"""
    def available(stage: str, option_id: str) -> int:
        return sum(
            1
            for g in groups
            if g["stage"] == stage and (not g["target_option_ids"] or option_id in g["target_option_ids"])
        )

    for o in options:
        if o["kind"] == "defer":
            need = E4_MIN_DEFER
        else:
            need = E4_MIN
        for stage, minimum in need.items():
            if available(stage, o["key"]) < minimum:
                raise TopicValidationError(
                    f"议题 {topic_id} 的选项 {o['key']} 在 {stage} 阶段素材不足："
                    f"需要至少 {minimum} 组，实际 {available(stage, o['key'])} 组"
                )


def _validate_sources(topic_id: str, sources: list) -> list[dict]:
    out, ids = [], []
    for s in sources:
        _require(s, "id")
        _require(s, "title")
        sid = str(s["id"]).strip()
        if sid in ids:
            raise TopicValidationError(f"议题 {topic_id} 的来源 id 重复：{sid}")
        ids.append(sid)
        if s.get("source_type") and s["source_type"] not in ALLOWED_SOURCE_TYPES:
            raise TopicValidationError(
                f"议题 {topic_id} 来源 {sid} 的 source_type 必须是 {sorted(ALLOWED_SOURCE_TYPES)}"
            )
        # 来源级 verified 已废弃（核验在 claim 上），旧文件若带此字段仍须是布尔值
        if not isinstance(s.get("verified", False), bool):
            raise TopicValidationError(f"议题 {topic_id} 来源 {sid} 的 verified 必须是布尔值")
        out.append(
            {
                "id": sid,
                "title": str(s["title"]),
                "url": str(s.get("url", "")),
                "source_type": s.get("source_type", "news"),
                "publisher": str(s.get("publisher", "")),
                "published_at": str(s.get("published_at", "")),
                "language": str(s.get("language", "")),
                "checked_at": str(s.get("checked_at", "")),
                "note": str(s.get("note", "")),
            }
        )
    return out


def _legacy_groups(data: dict) -> list[dict]:
    """旧 schema 的 challenge_script → challenge_groups（单组、全选项）。"""
    script = data.get("challenge_script") or {}
    mapping = [
        ("clarification", "clarification"),
        ("counter", "counter_argument"),
        ("condition", "condition_change"),
    ]
    groups = []
    for idx, (legacy_phase, stage) in enumerate(mapping):
        texts = [str(t) for t in script.get(legacy_phase) or [] if str(t).strip()]
        if not texts:
            continue
        groups.append(
            {
                "group_key": f"legacy-{legacy_phase}",
                "stage": stage,
                "sequence": (idx + 1) * 10,
                "bridge": "",
                "target_option_ids": [],
                "claim_ids": [],
                "source_ids": [],
                "variants": [
                    {"intensity": 1, "text": texts[0]},
                    {"intensity": 2, "text": texts[min(1, len(texts) - 1)]},
                ],
            }
        )
    return groups


def legacy_projections(claims: list[dict]) -> dict:
    """从 claims 生成旧的 facts/opinions/hypotheses，供未迁移的页面与提示词使用。"""
    facts, opinions, hypotheses = [], [], []
    for c in claims:
        if c["kind"] == "fact":
            facts.append(
                {
                    "text": c["text"],
                    "label": c["label"],
                    "source_ids": [r["source_id"] for r in c["source_refs"]],
                    "verification": c["verification"],
                    "is_key": c["is_key"],
                }
            )
        elif c["kind"] == "opinion":
            opinions.append({"label": c["label"] or c["holder"], "text": c["text"], "holder": c["holder"]})
        else:
            hypotheses.append({"text": c["text"], "note": c["basis"], "label": c["label"]})
    return {"facts": facts, "opinions": opinions, "hypotheses": hypotheses}


def legacy_claims_from_fields(data: dict, existing: list[dict] | None = None) -> list[dict]:
    """旧字段（facts/opinions/hypotheses）→ claims，供管理端旧表单写入使用。

    已有 claim 中同 kind、同 text 的条目沿用原 id，这样人工审核过的 verified
    能由 _keep_reviewed_verification 按“文本未改”保留；其余一律按未审核处理。
    """
    claims = _legacy_claims(data)
    by_key = {(c.get("kind"), c.get("text")): c for c in (existing or [])}
    for claim in claims:
        matched = by_key.get((claim["kind"], claim["text"]))
        if not matched:
            continue
        if matched.get("id"):
            claim["id"] = matched["id"]
        # 旧表单无法表达核验状态：文本未改的条目沿用已审核结果，避免编辑一处就把
        # 其他条目的 disputed/unverifiable 全部打回 pending。
        for field in ("verification", "verification_note", "check_level", "dispute_note"):
            if matched.get(field) is not None:
                claim[field] = matched[field]
    return claims


def validate_topic_dict(data: dict, *, allow_verified: bool = False,
                        check_coverage: bool = True) -> dict:
    """校验并规范化单个议题 JSON；返回规范化后的 dict。"""
    _require(data, "id")
    _require(data, "title")
    _require(data, "summary")
    _require(data, "context")
    if "question" in data and data["question"] is not None and not str(data["question"]).strip():
        raise TopicValidationError(f"议题 {data['id']} 的 question 若提供则不能为空白")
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

    options = _normalize_options(topic_id, data.get("options") or [])
    stance_ids = [o["key"] for o in options if o["kind"] == "stance"]

    opposites = data.get("stance_opposites") or {}
    for k, v in opposites.items():
        if k not in stance_ids:
            raise TopicValidationError(f"议题 {topic_id} stance_opposites 引用了不存在的立场：{k}")
        targets = v if isinstance(v, list) else [v]
        for t in targets:
            if t not in stance_ids:
                raise TopicValidationError(
                    f"议题 {topic_id} stance_opposites['{k}'] 引用了不存在的立场：{t}"
                )

    sources = _validate_sources(topic_id, data.get("sources") or [])
    source_ids = [s["id"] for s in sources]

    raw_claims = data.get("claims")
    legacy_claims = raw_claims is None
    if legacy_claims:
        raw_claims = _legacy_claims(data)
    # 新版内容必须至少有一条 claim；旧格式草稿（无 facts）保持原有的宽松行为
    claims = _validate_claims(topic_id, raw_claims, source_ids, allow_verified=allow_verified,
                              required=not legacy_claims)
    claim_ids = [c["id"] for c in claims]

    raw_groups = data.get("challenge_groups")
    is_new_schema = raw_groups is not None
    if not is_new_schema:
        raw_groups = _legacy_groups(data)
        # 旧脚本是全体通用的，补上“面向全部立场”，满足反方挑战的定向要求
        for g in raw_groups:
            if g["stage"] == "counter_argument" and not g["target_option_ids"]:
                g["target_option_ids"] = list(stance_ids)
    if raw_groups:
        groups = _validate_groups(topic_id, raw_groups, claim_ids, source_ids, stance_ids)
        if is_new_schema and check_coverage:
            # E4 覆盖只对新版内容强制执行；旧脚本（过渡产物）不检查
            _check_coverage(topic_id, groups, options)
    else:
        groups = []

    related = data.get("related_topic_ids") or []
    if topic_id in related:
        raise TopicValidationError(f"议题 {topic_id} 不能把自己列为相关议题")

    legacy = legacy_projections(claims)
    return {
        "id": topic_id,
        "schema_version": str(data.get("schema_version", "1.0")),
        "title": str(data["title"]),
        "domain": domain,
        "summary": str(data["summary"]),
        "epigraph": str(data.get("epigraph", "")),
        "context": str(data["context"]),
        "question": str(data.get("question") or "").strip(),
        "judgment_prompt": str(data.get("judgment_prompt", "")),
        "stakeholders": data.get("stakeholders") or [],
        "options": options,
        "stance_opposites": opposites,
        "claims": claims,
        "challenge_groups": groups,
        "consideration_dimensions": data.get("consideration_dimensions") or [],
        "feedback_note": str(data.get("feedback_note", "")),
        "related_reading": data.get("related_reading") or [],
        "challenge_script": data.get("challenge_script") or {},
        "related_topic_ids": related,
        "status": status,
        "version": int(data.get("version", 1)),
        "reviewer": str(data.get("reviewer", "")),
        "review_note": str(data.get("review_note", "")),
        "sources": sources,
        **legacy,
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
