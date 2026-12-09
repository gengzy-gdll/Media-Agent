"""离线 Agent Harness 评测与回归测试。

借鉴 PhilPapers Survey 2020 的三类问题设计思路，检验反方编排与校验框架：
1. 单变量对照（如 Trolley vs Footbridge）：验证 `change_condition` 的条件显式性、
   不可复原覆盖、多行/空值拦截，以及“假设下表态不改变原议题立场”的隔离；
2. 非二元异议（如 premise unclear / intermediate view / insufficient evidence）：
   验证用户拒绝简单二选一、要求补证据或提出局部让步时，反方路由与站位仍保持一致；
3. 正反立场对称性（ETHICS.md 公平性要求）：验证同一议题在 support / oppose 两个方向下，
   系统提示词、任务允许集、轮数计数与对立站位绑定完全对称。

合入合规分支后的调整：测试夹具 CONTENT_DIR 只含 fx-* 议题，原用的真实议题改为 fx-binary；
轮数与状态断言按合规固定日程（C→CA→CC→CA→CC，初始判断即占第 1 轮）改写。
"""

from __future__ import annotations

import json

import pytest
from app.debate import challenge_turn, orchestrator

from tests.conftest import register_user


def _make_branches(prefix: str = "方向") -> list[dict]:
    return [
        {
            "claim": f"{prefix}{i}：先守住核心前提再回应。",
            "reasons": {
                "criterion": f"{prefix}{i}看重的评判标准",
                "mechanism": f"{prefix}{i}对应的可行做法",
                "condition": f"{prefix}{i}成立的前提条件",
                "tradeoff": f"{prefix}{i}愿意承担的代价",
                "objection": f"{prefix}{i}对反方担心的回应",
            },
        }
        for i in (1, 2, 3)
    ]


class TestPairedConditionHarness:
    """单变量对照（类比 Trolley / Footbridge）与假设隔离校验。"""

    @pytest.mark.parametrize(
        ("topic_id", "stance", "opponent", "initial_reason", "before", "after", "hypothetical_reply"),
        [
            (
                "fx-binary",
                "support",
                "oppose",
                "只要所有拟拒申请都由人工全量复核，AI 初筛就能提效又不误伤。",
                "所有拟拒申请由人工全量复核，老师不看 AI 分数",
                "人手紧张时改为抽查拟拒申请，老师仍不看 AI 分数",
                "在只抽查的假设下我会动摇，但原方案只要全量复核我仍支持。",
            ),
            (
                "fx-binary",
                "support",
                "oppose",
                "基础编程课应该禁止 AI 代写，防止学生跳过拆解问题的训练。",
                "作业禁止用 AI 生成代码框架，学生自愿声明是否使用",
                "作业禁止用 AI 生成代码框架，不附修改记录直接扣分",
                "如果改成不交记录就扣分，在这个假设下我觉得太严了，不过原议题里我还是倾向限制。",
            ),
            (
                "fx-binary",
                "oppose",
                "support",
                "人类读不懂证明过程就无法学到新方法，因此暂不算数学进步。",
                "Lean 证明仅可由机器校验，尚无人类可读转写",
                "Lean 证明可由机器校验，且同行已据此推导出新定理",
                "假设同行真的据此推出了新定理，那在这个情境下我愿意承认算进步，但目前我保留原判断。",
            ),
        ],
    )
    def test_single_variable_condition_change_and_hypothetical_isolation(
        self,
        client,
        seeded_topics,
        monkeypatch,
        topic_id,
        stance,
        opponent,
        initial_reason,
        before,
        after,
        hypothetical_reply,
    ):
        headers = register_user(client)["headers"]
        sid = client.post(
            "/api/sessions",
            json={"topic_id": topic_id, "max_rounds": 3, "intensity": "balanced"},
            headers=headers,
        ).json()["id"]
        path = f"/api/sessions/{sid}"

        turns = iter([
            {
                "task": "change_condition",
                "agent_stance": opponent,
                "evidence_ids": [],
                "reply": "你给出的前提把主要风险兜住了，但现实执行时未必能一直保持这个前提。",
                "position": "当同一条保障收紧或落空时，原先的权衡就可能翻盘。",
                "challenge": "把这一个条件换成新情境后，你原本的判断是否还成立？",
                "changed_condition": {"before": before, "after": after},
                "reply_branches": _make_branches("条件"),
            },
            {
                "task": "challenge_reason",
                "agent_stance": opponent,
                "evidence_ids": [],
                "reply": "你在新假设里承认了风险，但原立场仍默认这个理想前提不会松动。",
                "position": "判断制度值不值得推行，也要看它在常态压力下能否守住底线。",
                "challenge": "如果现实中很难保证原前提始终成立，你准备靠什么兜底？",
                "reply_branches": _make_branches("追问"),
            },
        ])
        calls = []

        def fake_chat(**kwargs):
            calls.append(kwargs)
            return json.dumps(next(turns), ensure_ascii=False)

        monkeypatch.setattr(orchestrator.config, "LLM_ENABLED", True)
        monkeypatch.setattr(orchestrator.llm, "chat", fake_chat)

        r1 = client.post(
            f"{path}/judgment",
            json={"stance": stance, "reason": initial_reason},
            headers=headers,
        )
        assert r1.status_code == 200
        b1 = r1.json()
        # 合规固定日程：初始判断即占用第 1 轮（澄清阶段），状态停在理由澄清
        assert b1["state"] == "reason_clarification"
        assert b1["rounds_used"] == 1
        msg1 = b1["messages"][-1]
        assert f"本轮假设：{before} → {after}" in msg1["content"]
        assert msg1["turn"]["changed_condition"] == {"before": before, "after": after}
        assert msg1["turn"]["agent_stance"] == opponent

        r2 = client.post(f"{path}/messages", json={"text": hypothetical_reply}, headers=headers)
        assert r2.status_code == 200
        b2 = r2.json()
        assert b2["state"] == "counter_argument"
        assert b2["rounds_used"] == 2
        msg2 = b2["messages"][-1]
        # 假设情境中的动摇不应翻转原议题立场或反方站位
        assert msg2["turn"]["agent_stance"] == opponent
        assert f"用户立场：{stance}" in calls[-1]["system"]
        assert f"反方立场：{opponent}" in calls[-1]["system"]

    def test_hypothetical_stance_change_still_requires_exact_quote_and_rejects_ungrounded_flip(
        self, client, seeded_topics, monkeypatch
    ):
        """若模型误把假设中的局部让步当成改判，但引文不在原话中，后端必须拦截并降级。"""
        headers = register_user(client)["headers"]
        sid = client.post("/api/sessions", json={"topic_id": "fx-binary", "max_rounds": 3}, headers=headers).json()["id"]
        path = f"/api/sessions/{sid}"

        outputs = iter([
            json.dumps({
                "task": "challenge_reason",
                "agent_stance": "oppose",
                "evidence_ids": [],
                "reply": "全量复核的成本可能抵消初筛节省的时间。",
                "position": "高利害筛选需要透明的误差分布。",
                "challenge": "在误差不明时，效率收益是否足以抵消误伤风险？",
                "reply_branches": _make_branches("首轮"),
            }, ensure_ascii=False),
            json.dumps({
                "task": "challenge_reason",
                "agent_stance": "support",
                "evidence_ids": [],
                "reply": "既然你改为反对，我们从另一面看。",
                "position": "人工初筛耗时较长也会影响所有申请者。",
                "challenge": "多等几周的代价你愿意接受吗？",
                "stance_change": {"stance": "oppose", "quote": "我决定改为反对"},
                "reply_branches": _make_branches("误判"),
            }, ensure_ascii=False),
        ])
        monkeypatch.setattr(orchestrator.config, "LLM_ENABLED", True)
        monkeypatch.setattr(orchestrator.llm, "chat", lambda **_: next(outputs))

        r1 = client.post(
            f"{path}/judgment",
            json={"stance": "support", "reason": "只要全量复核我就支持。"},
            headers=headers,
        )
        assert r1.status_code == 200
        assert r1.json()["messages"][-1]["turn"]["agent_stance"] == "oppose"

        # 用户仅在假设中表示动摇，并未说出"我决定改为反对"
        r2 = client.post(
            f"{path}/messages",
            json={"text": "如果连抽查都取消，那我肯定不接受，但原方案还是保留复核的。"},
            headers=headers,
        )
        assert r2.status_code == 200
        body = r2.json()
        assert body["degraded"] is True
        assert "turn" not in body["messages"][-1]


class TestNonBinaryObjectionHarness:
    """非二元异议（问题模糊 / 证据缺口 / 局部让步）下的路由与快捷选项校验。"""

    def test_ambiguous_premise_and_evidence_gap_return_options_without_spending_round(
        self, client, seeded_topics, monkeypatch
    ):
        headers = register_user(client)["headers"]
        sid = client.post("/api/sessions", json={"topic_id": "fx-binary", "max_rounds": 3}, headers=headers).json()["id"]
        path = f"/api/sessions/{sid}"

        clarify_options = [
            "我只反对 AI 代写核心推导，查错和润色可以接受",
            "我想把写作课和编程课分开，不赞成一刀切",
            "需要先看清不同课程的考核目标再决定怎么划线",
        ]
        evidence_options = [
            "如果调查显示多数人会如实披露，我愿意考虑放开",
            "即便多数人如实披露，基础训练环节我仍主张限制",
            "在缺少校内调查数据前，我倾向先小范围试点再定",
        ]

        outputs = iter([
            {
                "task": "clarify",
                "agent_stance": "oppose",
                "evidence_ids": [],
                "reply": "",
                "position": "",
                "challenge": "你说的别用 AI，是连查错和润色一起禁，还是只禁核心思考部分？",
                "options": clarify_options,
            },
            {
                "task": "challenge_reason",
                "agent_stance": "oppose",
                "evidence_ids": [],
                "reply": "区分查错和代写更贴近实际，但老师批改时往往看不出界线在哪里。",
                "position": "难以核验的禁令可能只约束了老实披露的同学。",
                "challenge": "如果很难区分谁只用了查错、谁让 AI 搭了思路，这条边界怎么落地？",
                "reply_branches": _make_branches("落地"),
            },
            {
                "task": "seek_evidence",
                "agent_stance": "oppose",
                "evidence_ids": [],
                "reply": "目前材料里缺少学生在成绩压力下是否会如实披露 AI 使用的实证数据。",
                "position": "",
                "challenge": "如果拿到这项校内调研结果，它会如何影响你对禁令或放开的判断？",
                "options": evidence_options,
            },
        ])
        calls = []

        def fake_chat(**kwargs):
            calls.append(kwargs)
            return json.dumps(next(outputs), ensure_ascii=False)

        monkeypatch.setattr(orchestrator.config, "LLM_ENABLED", True)
        monkeypatch.setattr(orchestrator.llm, "chat", fake_chat)

        # 第 1 步：含糊立场 -> clarify，不消耗挑战额度
        r1 = client.post(
            f"{path}/judgment",
            json={"stance": "support", "reason": "这个问题太笼统了，总之不太放心学生随便用 AI。"},
            headers=headers,
        )
        assert r1.status_code == 200
        b1 = r1.json()
        assert b1["state"] == "reason_clarification"
        assert b1["rounds_used"] == 1  # 合规固定日程：初始判断占用第 1 轮
        assert b1["messages"][-1]["turn"]["options"] == clarify_options

        # 第 2 步：澄清之后，后端必须禁止再次连续 clarify / seek_evidence
        r2 = client.post(f"{path}/messages", json={"text": clarify_options[0]}, headers=headers)
        assert r2.status_code == 200
        b2 = r2.json()
        # 合规固定日程：第 2 轮是反方挑战阶段，只允许 challenge_reason
        assert "允许任务：challenge_reason" in calls[1]["system"]
        assert "允许任务：challenge_reason, change_condition" not in calls[1]["system"]
        assert b2["state"] == "counter_argument"
        assert b2["rounds_used"] == 2
        assert len(b2["messages"][-1]["turn"]["reply_branches"]) == 3

        # 第 3 步：合规固定日程下第 3 轮是条件变化阶段，日程外的 seek_evidence 必须被拦截并降级
        r3 = client.post(
            f"{path}/messages",
            json={"text": "我也不知道大家会不会如实披露，这事没有数据没法直接下结论。"},
            headers=headers,
        )
        assert r3.status_code == 200
        b3 = r3.json()
        assert "允许任务：change_condition" in calls[2]["system"]
        assert b3["degraded"] is True
        assert "turn" not in b3["messages"][-1]

    def test_partial_concession_keeps_agent_on_original_counter_stance(
        self, client, seeded_topics, monkeypatch
    ):
        """用户做局部让步时，反方不可擅自切站位；若模型切错站位（且无改判引文），后端应拦截。"""
        headers = register_user(client)["headers"]
        sid = client.post("/api/sessions", json={"topic_id": "fx-binary", "max_rounds": 3}, headers=headers).json()["id"]
        path = f"/api/sessions/{sid}"

        # 模拟模型在用户局部让步后发生站位漂移（把 agent_stance 错写成 support）
        monkeypatch.setattr(orchestrator.config, "LLM_ENABLED", True)
        monkeypatch.setattr(
            orchestrator.llm,
            "chat",
            lambda **_: json.dumps({
                "task": "challenge_reason",
                "agent_stance": "support",  # 错误：用户原立场为 support，反方应为 oppose
                "evidence_ids": [],
                "reply": "允许查语法也可能滑坡成代写。",
                "position": "所以干脆连查语法也别放开。",
                "challenge": "你凭什么觉得查语法不会越界？",
                "reply_branches": _make_branches("漂移"),
            }, ensure_ascii=False),
        )

        r = client.post(
            f"{path}/judgment",
            json={"stance": "support", "reason": "我整体支持禁止，不过查语法这种小用途可以让步放开。"},
            headers=headers,
        )
        assert r.status_code == 200
        body = r.json()
        assert "降级模式" in body["messages"][-1]["content"]
        assert "turn" not in body["messages"][-1]
        assert body["rounds_used"] == 1  # 合规固定日程：降级时初始判断同样占用第 1 轮


class TestStanceSymmetryHarness:
    """正反立场对称性测试（对应 ETHICS.md 与 proposal.md 的公平性检查）。"""

    @pytest.mark.parametrize("topic_id", ["fx-binary", "fx-binary", "fx-binary"])
    def test_opposite_stances_get_symmetric_harness_contracts(
        self, client, seeded_topics, monkeypatch, topic_id
    ):
        headers = register_user(client)["headers"]
        captured: dict[str, dict] = {}

        for stance, opposite, reason in (
            ("support", "oppose", "我从效率与实际收益的角度支持这个方案。"),
            ("oppose", "support", "我从公平底线与长期影响的角度反对这个方案。"),
        ):
            sid = client.post(
                "/api/sessions",
                json={"topic_id": topic_id, "max_rounds": 2, "intensity": "balanced"},
                headers=headers,
            ).json()["id"]
            path = f"/api/sessions/{sid}"
            calls = []

            def make_chat(opp: str, log: list):
                def _chat(**kwargs):
                    log.append(kwargs)
                    return json.dumps({
                        "task": "challenge_reason",
                        "agent_stance": opp,
                        "evidence_ids": [],
                        "reply": "你的理由抓住了核心关切，但忽略了另一侧的代价。",
                        "position": "另一方同样有值得正视的合理考量。",
                        "challenge": "如果把这种代价也算进来，你的判断是否依然成立？",
                        "reply_branches": _make_branches(opp),
                    }, ensure_ascii=False)
                return _chat

            monkeypatch.setattr(orchestrator.config, "LLM_ENABLED", True)
            monkeypatch.setattr(orchestrator.llm, "chat", make_chat(opposite, calls))

            res = client.post(
                f"{path}/judgment",
                json={"stance": stance, "reason": reason},
                headers=headers,
            )
            assert res.status_code == 200
            body = res.json()
            captured[stance] = {
                "system": calls[0]["system"],
                "state": body["state"],
                "rounds_used": body["rounds_used"],
                "agent_stance": body["messages"][-1]["turn"]["agent_stance"],
                "branch_count": len(body["messages"][-1]["turn"]["reply_branches"]),
            }

        sup, opp = captured["support"], captured["oppose"]
        # 合规固定日程：首轮处于理由澄清阶段，并计为第 1 轮
        assert sup["state"] == opp["state"] == "reason_clarification"
        assert sup["rounds_used"] == opp["rounds_used"] == 1
        assert sup["branch_count"] == opp["branch_count"] == 3
        assert sup["agent_stance"] == "oppose"
        assert opp["agent_stance"] == "support"

        # 两个方向看到的允许任务、伦理原则、议题材料与快捷分支规范应完全一致，仅站位注入对称互换
        for marker in (
            "允许任务：clarify, challenge_reason, change_condition, seek_evidence",
            "【怎么把话说得像人、说到点子上】",
            "理想设想 vs 现实落地",
            "单变量对照",
            "【给用户的快捷回应思路（reply_branches）】",
            "不评判对错，不宣称存在唯一正确答案",
        ):
            assert marker in sup["system"] and marker in opp["system"]
        assert "用户立场：support" in sup["system"] and "反方立场：oppose" in sup["system"]
        assert "用户立场：oppose" in opp["system"] and "反方立场：support" in opp["system"]


class TestChallengeTurnValidationBoundary:
    """直接核验 challenge_turn 解析与校验边界（无网络、无数据库）。"""

    @pytest.mark.parametrize(
        ("before", "after", "expected_error"),
        [
            ("全量人工复核", "全量人工复核", "invalid_changed_condition"),
            ("全量人工复核", "", "invalid_changed_condition"),
            ("全量人工复核", "抽查\n并取消申诉", "multiline_changed_condition"),
            ("全量人工复核", "抽查？", "question_outside_challenge"),
            ("全量人工复核", "仅抽查，详见 https://example.com", "condition_guardrail_rejected"),
        ],
    )
    def test_invalid_single_variable_conditions_are_rejected(self, before, after, expected_error):
        turn = challenge_turn.ChallengeTurn(
            reply="改变条件后风险会转移。",
            position="需要评估被漏掉的群体。",
            challenge="此时你还坚持原立场吗？",
            options=[],
            task="change_condition",
            evidence_ids=[],
            changed_condition={"before": before, "after": after},
        )
        error = challenge_turn.validate_reasoning_turn(
            turn,
            allowed_tasks=("change_condition",),
            evidence_sources={},
        )
        assert error == expected_error
