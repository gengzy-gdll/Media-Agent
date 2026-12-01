"""单元测试：会话状态机与轮数限制（直接驱动编排器）。"""

from __future__ import annotations

import uuid

import pytest

from app.debate import orchestrator
from app.models import SessionRecord, Topic


def make_topic(challenge_script: dict | None = None) -> Topic:
    return Topic(
        id="t-" + uuid.uuid4().hex[:8],
        title="测试议题",
        domain="ai",
        summary="测试用",
        context="测试用",
        epigraph="测试引言",
        facts=[{"text": "事实一", "source_ids": []}],
        opinions=[{"label": "支持", "text": "效率优先"}],
        hypotheses=[{"text": "误差分布未知", "note": "待核实"}],
        stakeholders=[{"role": "学生", "interest": "公平"}],
        options=[
            {"key": "support", "label": "支持"},
            {"key": "oppose", "label": "反对"},
        ],
        stance_opposites={"support": "oppose", "oppose": "support"},
        challenge_script=challenge_script
        or {
            "clarification": ["澄清脚本"],
            "counter": ["反方脚本一", "反方脚本二", "反方脚本三"],
            "condition": ["条件变化脚本"],
            "recap": ["复盘脚本"],
        },
        status="draft",
    )


def make_session(topic: Topic, max_rounds: int = 3) -> SessionRecord:
    return SessionRecord(
        id=uuid.uuid4().hex[:20],
        topic_id=topic.id,
        user_id=1,
        state="reason_clarification",
        intensity="balanced",
        max_rounds=max_rounds,
        rounds_used=0,
    )


@pytest.fixture()
def topic_with_session(db):
    topic = make_topic()
    db.add(topic)
    session = make_session(topic)
    db.add(session)
    db.commit()
    return topic, session


class TestStateMachine:
    def test_clarification_uses_script_when_no_model(self, db, topic_with_session):
        topic, session = topic_with_session
        step = orchestrator.clarification_step(db, topic, session, "我支持因为效率高")
        assert step.degraded is True
        assert "澄清脚本" in step.content
        assert session.state == "reason_clarification"

    def test_first_message_moves_to_counter(self, db, topic_with_session):
        topic, session = topic_with_session
        orchestrator.add_message(db, session.id, "user", "因为效率", "reason_clarification")
        step = orchestrator.step_after_user_message(db, topic, session, "因为效率")
        orchestrator.add_message(db, session.id, "agent", step.content, session.state)
        db.commit()
        assert session.state == "counter_argument"
        assert session.rounds_used == 1
        assert step.degraded is True

    def test_round_cap_enforced(self, db, topic_with_session):
        """模型关闭时保留原挑战阶段，并在耗尽额度后用脚本复盘。"""
        topic, session = topic_with_session
        orchestrator.step_after_user_message(db, topic, session, "答一")
        assert session.state == "counter_argument"
        orchestrator.step_after_user_message(db, topic, session, "答二")
        assert session.state == "counter_argument"
        assert session.rounds_used == 2
        orchestrator.step_after_user_message(db, topic, session, "答三")
        assert session.state == "condition_change"
        assert session.rounds_used == 3
        step = orchestrator.step_after_user_message(db, topic, session, "答四")
        assert session.state == "rejudgment"
        assert session.rounds_used == 3
        assert step.degraded and step.content == "复盘脚本"
        with pytest.raises(ValueError):
            orchestrator.step_after_user_message(db, topic, session, "答五")

    def test_round_cap_is_5(self, db):
        topic = make_topic()
        db.add(topic)
        session = make_session(topic, max_rounds=5)
        db.add(session)
        db.commit()
        orchestrator.step_after_user_message(db, topic, session, "一")
        for i in range(4):
            orchestrator.step_after_user_message(db, topic, session, f"{i+2}")
        assert session.rounds_used == 5
        assert session.state == "condition_change"

    def test_binary_stance_options(self, db, topic_with_session):
        topic, _ = topic_with_session
        assert orchestrator.validate_stance(topic, "support")
        assert orchestrator.validate_stance(topic, "oppose")
        assert not orchestrator.validate_stance(topic, "conditional")
        assert not orchestrator.validate_stance(topic, "undecided")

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
