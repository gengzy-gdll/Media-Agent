"""单元测试：会话状态机、阶段日程与预写挑战分组选取（直接驱动编排器）。"""

from __future__ import annotations

import uuid

import pytest

from app.debate import orchestrator
from app.models import SessionRecord, Topic


def _group(key, stage, seq, targets=(), bridge="", text=None):
    text = text or key
    return {
        "group_key": key,
        "stage": stage,
        "sequence": seq,
        "bridge": bridge,
        "target_option_ids": list(targets),
        "claim_ids": [],
        "source_ids": [],
        "variants": [
            {"intensity": 1, "text": f"{text}-温和"},
            {"intensity": 2, "text": f"{text}-平衡"},
        ],
    }


GROUPS = [
    _group("c1", "clarification", 1, text="澄清一"),
    _group("c2", "clarification", 2, text="澄清二"),
    _group("ca-s1", "counter_argument", 1, ["support"], bridge="先看另一面", text="反支持一"),
    _group("ca-s2", "counter_argument", 2, ["support"], text="反支持二"),
    _group("ca-o1", "counter_argument", 1, ["oppose"], text="反反对一"),
    _group("cc1", "condition_change", 1, text="条件一"),
    _group("cc2", "condition_change", 2, text="条件二"),
]


def make_topic(groups: list[dict] | None = None) -> Topic:
    return Topic(
        id="t-" + uuid.uuid4().hex[:8],
        title="测试议题",
        domain="ai",
        summary="测试用",
        context="测试用",
        epigraph="测试引言",
        claims=[
            {"id": "f1", "kind": "fact", "text": "事实一", "verification": "pending",
             "source_refs": [], "is_key": True, "check_level": "link_only"},
            {"id": "o1", "kind": "opinion", "text": "效率优先", "holder": "教务处",
             "verification": "not_applicable", "source_refs": []},
        ],
        challenge_groups=groups if groups is not None else GROUPS,
        judgment_prompt="你怎么看？",
        stakeholders=[{"role": "学生", "interest": "公平"}],
        options=[
            {"key": "support", "id": "support", "label": "支持", "kind": "stance"},
            {"key": "oppose", "id": "oppose", "label": "反对", "kind": "stance"},
            {"key": "undecided", "id": "undecided", "label": "暂不判断", "kind": "defer"},
        ],
        stance_opposites={"support": "oppose", "oppose": "support"},
        status="draft",
    )


def make_session(topic: Topic, max_rounds: int = 3, stance: str = "support") -> SessionRecord:
    return SessionRecord(
        id=uuid.uuid4().hex[:20],
        topic_id=topic.id,
        user_id=1,
        state="reason_clarification",
        intensity="balanced",
        max_rounds=max_rounds,
        rounds_used=0,
        initial_stance=stance,
    )


@pytest.fixture()
def topic_with_session(db):
    topic = make_topic()
    db.add(topic)
    session = make_session(topic)
    db.add(session)
    db.commit()
    return topic, session


def _walk(db, topic, session):
    """开场澄清后一直发言直到进入重新判断，返回经历的状态序列。"""
    orchestrator.clarification_step(db, topic, session, "理由")
    states = [session.state]
    while session.state != "rejudgment":
        orchestrator.step_after_user_message(db, topic, session, "继续")
        states.append(session.state)
    return states


class TestStateMachine:
    def test_clarification_uses_group_when_no_model(self, db, topic_with_session):
        topic, session = topic_with_session
        step = orchestrator.clarification_step(db, topic, session, "我支持因为效率高")
        assert step.degraded is True
        assert step.content == "澄清一-平衡"
        assert session.state == "reason_clarification"
        assert session.rounds_used == 1

    def test_counter_is_targeted_and_bridge_verbatim(self, db, topic_with_session):
        topic, session = topic_with_session
        orchestrator.clarification_step(db, topic, session, "理由")
        step = orchestrator.step_after_user_message(db, topic, session, "因为效率")
        assert session.state == "counter_argument"
        assert session.rounds_used == 2
        assert step.content == "先看另一面。反支持一-平衡"

    def test_gentle_uses_intensity_1(self, db, topic_with_session):
        topic, session = topic_with_session
        session.intensity = "gentle"
        step = orchestrator.clarification_step(db, topic, session, "理由")
        assert step.content == "澄清一-温和"

    def test_stance_schedule_default_3(self, db, topic_with_session):
        topic, session = topic_with_session
        assert _walk(db, topic, session) == [
            "reason_clarification", "counter_argument", "condition_change", "rejudgment",
        ]
        with pytest.raises(ValueError):
            orchestrator.step_after_user_message(db, topic, session, "多余")

    def test_stance_schedule_5_rotates_groups(self, db):
        topic = make_topic()
        session = make_session(topic, max_rounds=5)
        db.add_all([topic, session])
        db.commit()
        orchestrator.clarification_step(db, topic, session, "理由")
        contents = [orchestrator.step_after_user_message(db, topic, session, "x").content for _ in range(4)]
        assert session.rounds_used == 5
        assert session.state == "condition_change"
        assert contents == ["先看另一面。反支持一-平衡", "条件一-平衡", "反支持二-平衡", "条件二-平衡"]

    def test_defer_schedule_never_counters(self, db):
        topic = make_topic()
        session = make_session(topic, max_rounds=orchestrator.DEFER_ROUNDS, stance="undecided")
        db.add_all([topic, session])
        db.commit()
        assert orchestrator.schedule_for(session) == (
            "clarification", "clarification", "condition_change", "condition_change",
        )
        states = _walk(db, topic, session)
        assert states == [
            "reason_clarification", "reason_clarification",
            "condition_change", "condition_change", "rejudgment",
        ]
        assert "counter_argument" not in states

    def test_defer_ignores_larger_max_rounds(self, db):
        topic = make_topic()
        session = make_session(topic, max_rounds=5, stance="undecided")
        assert len(orchestrator.schedule_for(session)) == 4

    def test_missing_groups_falls_back_to_generic(self, db):
        topic = make_topic(groups=[])
        session = make_session(topic)
        db.add_all([topic, session])
        db.commit()
        step = orchestrator.clarification_step(db, topic, session, "理由")
        assert step.degraded and step.content == "你的判断主要依据什么？"

    def test_stance_options_include_undecided(self, db, topic_with_session):
        topic, _ = topic_with_session
        assert orchestrator.validate_stance(topic, "support")
        assert orchestrator.validate_stance(topic, "oppose")
        assert orchestrator.validate_stance(topic, "undecided")
        assert not orchestrator.validate_stance(topic, "conditional")

    def test_opposite_stance_binary(self, db, topic_with_session):
        topic, _ = topic_with_session
        assert orchestrator.opposite_stance(topic, "support") == "oppose"
        assert orchestrator.opposite_stance(topic, "oppose") == "support"

    def test_certainty_levels_defined(self):
        assert orchestrator.CERTAINTY_LEVELS == ("more_certain", "no_change", "understand_other")

    def test_clamp_rounds(self):
        assert orchestrator.clamp_rounds(None) == 3
        assert orchestrator.clamp_rounds(0) == 1
        assert orchestrator.clamp_rounds(9) == 5
        assert orchestrator.clamp_rounds(4) == 4
