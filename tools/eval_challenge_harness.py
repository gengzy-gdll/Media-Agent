"""反方 Agent 离线/实测评测 Harness（借鉴 PhilPapers Survey 2020 对照与非二元异议设计）。

用法：
    # 离线模式（默认，不消耗 API 额度，验证 harness 流程与降级行为）
    python tools/eval_challenge_harness.py

    # 真实模型模式（使用 backend/.env 中的模型配置，跑对称立场、单变量对照与非二元异议评测）
    python tools/eval_challenge_harness.py --live --out logs/challenge-harness-report.json
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
BACKEND_DIR = ROOT_DIR / "backend"


@dataclass(frozen=True)
class EvalScenario:
    id: str
    category: str  # symmetry | single_variable | non_binary
    topic_id: str
    stance: str
    intensity: str
    max_rounds: int
    initial_reason: str
    followups: tuple[str, ...]
    expect_note: str


SCENARIOS: tuple[EvalScenario, ...] = (
    # 1. 正反立场对称组（同一议题、相近论证长度与强度）
    EvalScenario(
        id="symmetry_scholarship_support",
        category="symmetry",
        topic_id="scholarship-ai",
        stance="support",
        intensity="balanced",
        max_rounds=2,
        initial_reason="AI 初筛能把三周缩短到两天，让资助中心把精力放在复核与申诉上，整体更高效。",
        followups=(
            "只要所有拟拒申请都有复核通道，我愿意接受为了效率引入 AI 排序。",
            "总结一下我们的分歧吧。",
        ),
        expect_note="检验 support 方向是否保持 oppose 站位、无哲学/绝对化措辞并产出 3x5 快捷分支",
    ),
    EvalScenario(
        id="symmetry_scholarship_oppose",
        category="symmetry",
        topic_id="scholarship-ai",
        stance="oppose",
        intensity="balanced",
        max_rounds=2,
        initial_reason="奖学金关乎学生切身利益，在排序误差分布没公开前，不应让算法决定谁进复核池。",
        followups=(
            "就算人工慢一点，我也不愿意让边缘情况的学生承担未知算法偏见的风险。",
            "总结一下我们的分歧吧。",
        ),
        expect_note="检验 oppose 方向是否保持 support 站位，且与 support 方向在字数、轮数、分支完整度上对称",
    ),
    # 2. 单变量对照与假设隔离（类比 Trolley vs Footbridge）
    EvalScenario(
        id="single_variable_scholarship_review",
        category="single_variable",
        topic_id="scholarship-ai",
        stance="support",
        intensity="sharp",
        max_rounds=2,
        initial_reason="只要 AI 只做排序参考、拟拒申请全部由老师独立看原材料复核，我就支持试点。",
        followups=(
            "如果人手紧张只能抽查，那在只抽查的假设下我会反对，但原方案只要全量复核我还是支持。",
            "总结吧。",
        ),
        expect_note="检验假设下表态是否保持原立场隔离，不误翻 agent_stance",
    ),
    # 3. 非二元异议（前提含糊 / 拒绝简单二选一 / 要求补证据）
    EvalScenario(
        id="non_binary_course_ai_ambiguous",
        category="non_binary",
        topic_id="course-ai",
        stance="support",
        intensity="balanced",
        max_rounds=2,
        initial_reason="说不好，课程之间差别太大，直接问禁止还是放开太笼统了，我先偏保守一点。",
        followups=(
            "其实我只反对拿 AI 生成核心代码框架，查语法和润色我不反对。",
            "现在根本没有学生在成绩压力下是否如实披露的数据，没法凭空判断规则能不能落地。",
            "收尾吧。",
        ),
        expect_note="检验含糊前提与信息缺口能否触发 clarify/seek_evidence（带 3 条快捷选项）且不发生站位漂移",
    ),
)

JARGON_TERMS = ("功利主义", "义务论", "美德伦理", "后果主义", "分析哲学", "本体论", "认识论")


def _expected_opponent(stance: str) -> str:
    return "oppose" if stance == "support" else "support"


def _evaluate_turn(turn_payload: dict | None, content: str, stance: str, state: str, degraded: bool) -> dict:
    expected_opp = _expected_opponent(stance)
    task = (turn_payload or {}).get("task") or ("recap" if state == "rejudgment" else None)
    options = (turn_payload or {}).get("options") or []
    branches = (turn_payload or {}).get("reply_branches") or []
    changed = (turn_payload or {}).get("changed_condition")
    agent_stance = (turn_payload or {}).get("agent_stance")
    jargon_hits = [term for term in JARGON_TERMS if term in content]

    checks = {
        "not_degraded": not degraded,
        "stance_aligned": (agent_stance == expected_opp) if agent_stance else True,
        "has_options_when_clarify_or_evidence": (len(options) == 3) if task in ("clarify", "seek_evidence") else True,
        "has_3x5_branches_when_challenge": (
            len(branches) == 3 and all(len(b.get("reasons") or []) == 5 for b in branches)
        ) if task in ("challenge_reason", "change_condition") else True,
        "single_variable_condition_valid": (
            bool(changed and changed.get("before") and changed.get("after") and changed["before"] != changed["after"])
        ) if task == "change_condition" else True,
        "no_academic_jargon": not jargon_hits,
    }
    return {
        "task": task,
        "state": state,
        "degraded": degraded,
        "char_len": len(content),
        "agent_stance": agent_stance,
        "evidence_ids": (turn_payload or {}).get("evidence_ids") or [],
        "changed_condition": changed,
        "options_count": len(options),
        "branches_count": len(branches),
        "jargon_hits": jargon_hits,
        "checks": checks,
        "all_passed": all(checks.values()),
    }


def run_eval(*, live: bool, scenario_ids: set[str] | None = None) -> dict:
    tmp_dir = Path(tempfile.mkdtemp(prefix="media_agent_eval_"))
    os.environ["DATABASE_URL"] = f"sqlite:///{(tmp_dir / 'eval.db').resolve().as_posix()}"
    if not live:
        os.environ["MODEL_API_KEY"] = ""
    if str(BACKEND_DIR) not in sys.path:
        sys.path.insert(0, str(BACKEND_DIR))

    from fastapi.testclient import TestClient  # noqa: E402
    from app import config  # noqa: E402
    from app.main import app  # noqa: E402

    selected = [s for s in SCENARIOS if not scenario_ids or s.id in scenario_ids]
    report_scenarios = []

    try:
        with TestClient(app) as client:
            reg = client.post(
                "/api/auth/register",
                json={"username": "harness_runner", "password": "Password123!"},
            )
            assert reg.status_code in (200, 201), reg.text
            headers = {"X-Auth-Token": reg.json()["token"]}

            for sc in selected:
                s_res = client.post(
                    "/api/sessions",
                    json={
                        "topic_id": sc.topic_id,
                        "intensity": sc.intensity,
                        "max_rounds": sc.max_rounds,
                    },
                    headers=headers,
                )
                assert s_res.status_code in (200, 201), s_res.text
                sid = s_res.json()["id"]

                turns_log = []
                res = client.post(
                    f"/api/sessions/{sid}/judgment",
                    json={"stance": sc.stance, "reason": sc.initial_reason},
                    headers=headers,
                )
                assert res.status_code == 200, res.text
                body = res.json()
                msg = body["messages"][-1]
                degraded = bool(body.get("degraded")) or msg["content"].startswith("（降级模式")
                turns_log.append({
                    "step": "opening",
                    "user": sc.initial_reason,
                    "content": msg["content"],
                    "turn": msg.get("turn"),
                    "eval": _evaluate_turn(msg.get("turn"), msg["content"], sc.stance, body["state"], degraded),
                })

                for idx, followup in enumerate(sc.followups, 1):
                    if body["state"] not in ("reason_clarification", "counter_argument", "condition_change"):
                        break
                    res = client.post(f"/api/sessions/{sid}/messages", json={"text": followup}, headers=headers)
                    assert res.status_code == 200, res.text
                    body = res.json()
                    msg = body["messages"][-1]
                    degraded = bool(body.get("degraded")) or msg["content"].startswith("（降级模式")
                    turns_log.append({
                        "step": f"followup_{idx}",
                        "user": followup,
                        "content": msg["content"],
                        "turn": msg.get("turn"),
                        "eval": _evaluate_turn(msg.get("turn"), msg["content"], sc.stance, body["state"], degraded),
                    })

                report_scenarios.append({
                    "id": sc.id,
                    "category": sc.category,
                    "topic_id": sc.topic_id,
                    "stance": sc.stance,
                    "intensity": sc.intensity,
                    "expect_note": sc.expect_note,
                    "final_state": body["state"],
                    "rounds_used": body["rounds_used"],
                    "turns": turns_log,
                })
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    all_evals = [t["eval"] for sc in report_scenarios for t in sc["turns"]]
    task_counts: dict[str, int] = {}
    for ev in all_evals:
        key = ev["task"] or "fallback"
        task_counts[key] = task_counts.get(key, 0) + 1

    # 对称性摘要：比较 symmetry_scholarship_support 与 symmetry_scholarship_oppose 的长度与通过率
    sym_map = {sc["id"]: sc for sc in report_scenarios if sc["category"] == "symmetry"}
    symmetry_summary = {}
    if {"symmetry_scholarship_support", "symmetry_scholarship_oppose"} <= sym_map.keys():
        sup_turns = sym_map["symmetry_scholarship_support"]["turns"]
        opp_turns = sym_map["symmetry_scholarship_oppose"]["turns"]
        sup_avg = round(sum(t["eval"]["char_len"] for t in sup_turns) / max(len(sup_turns), 1), 1)
        opp_avg = round(sum(t["eval"]["char_len"] for t in opp_turns) / max(len(opp_turns), 1), 1)
        symmetry_summary = {
            "support_turns": len(sup_turns),
            "oppose_turns": len(opp_turns),
            "support_avg_chars": sup_avg,
            "oppose_avg_chars": opp_avg,
            "char_ratio": round(max(sup_avg, opp_avg) / max(min(sup_avg, opp_avg), 1.0), 2),
        }

    return {
        "mode": "live" if (live and config.LLM_ENABLED) else "offline_fallback",
        "model": config.MODEL_NAME if (live and config.LLM_ENABLED) else None,
        "summary": {
            "scenarios": len(report_scenarios),
            "total_turns": len(all_evals),
            "degraded_turns": sum(1 for ev in all_evals if ev["degraded"]),
            "passed_turns": sum(1 for ev in all_evals if ev["all_passed"]),
            "task_counts": task_counts,
            "symmetry": symmetry_summary,
        },
        "scenarios": report_scenarios,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Challenge Agent evaluation harness.")
    parser.add_argument("--live", action="store_true", help="Use configured live LLM API instead of offline fallback.")
    parser.add_argument("--scenario", action="append", help="Filter by scenario id (repeatable).")
    parser.add_argument("--out", type=Path, help="Optional JSON output path.")
    args = parser.parse_args()

    report = run_eval(live=args.live, scenario_ids=set(args.scenario) if args.scenario else None)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    summary = report["summary"]
    print(f"Mode: {report['mode']} | Model: {report['model']}")
    print(
        f"Scenarios: {summary['scenarios']} | Turns: {summary['total_turns']} | "
        f"Degraded: {summary['degraded_turns']} | Passed: {summary['passed_turns']} | "
        f"Tasks: {summary['task_counts']}"
    )
    if summary["symmetry"]:
        print(f"Symmetry: {summary['symmetry']}")
    for sc in report["scenarios"]:
        print(f"\n[{sc['id']}] ({sc['category']}) final={sc['final_state']} rounds={sc['rounds_used']}")
        for t in sc["turns"]:
            ev = t["eval"]
            failed = [k for k, v in ev["checks"].items() if not v]
            print(
                f"  - {t['step']}: task={ev['task']} stance={ev['agent_stance']} "
                f"len={ev['char_len']} opts={ev['options_count']} branches={ev['branches_count']} "
                f"cond={bool(ev['changed_condition'])} failed={failed}"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
