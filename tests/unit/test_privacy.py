"""单元测试：数据权限（默认开放、关闭清理、删除）与统计门槛/分组。"""

from __future__ import annotations

import uuid

import pytest

from app import aggregates
from app.models import Consent, Message, SessionRecord, User, utcnow
from tests.conftest import register_user


def make_user(db, age_group: str = "") -> User:
    u = User(
        username="tu" + uuid.uuid4().hex[:10],
        password_hash="x",
        salt="00",
        age_group=age_group,
    )
    db.add(u)
    db.flush()
    db.add(Consent(user_id=u.id))  # 默认全开
    db.commit()
    return u


def make_finished_session(db, user: User, topic_id: str, initial="support", final="oppose", changed=True, certainty=""):
    s = SessionRecord(
        id=uuid.uuid4().hex[:20],
        topic_id=topic_id,
        user_id=user.id,
        state="feedback",
        initial_stance=initial,
        initial_reason="理由",
        final_stance=final,
        final_reason="新理由",
        changed=changed,
        certainty_shift=certainty,
        finished_at=utcnow(),
        kept=True,
    )
    db.add(s)
    db.flush()
    db.add(Message(session_id=s.id, role="user", content="我的发言", state="counter_argument"))
    db.add(Message(session_id=s.id, role="agent", content="Agent 挑战", state="counter_argument"))
    db.commit()
    return s


@pytest.fixture()
def topic_id(db, seeded_topics):
    return next(iter(seeded_topics.keys()))


class TestRetention:
    def test_default_open_keeps_everything(self, client, db, topic_id):
        """v2：数据权限默认开放——完成后文本与立场都保留。"""
        u = make_user(db)
        s = make_finished_session(db, u, topic_id)
        row = db.query(Message).filter(Message.session_id == s.id).count()
        assert row == 2
        dist = aggregates.topic_distribution(db, topic_id)
        assert dist["overall"]["n"] >= 1

    def test_close_settings_purges_progressively(self, client, db, topic_id):
        u = make_user(db)
        s = make_finished_session(db, u, topic_id)
        # 关历史 → 文本删，stance 留（统计仍开）
        consent = db.get(Consent, u.id)
        consent.allow_history = False
        db.commit()
        from app.routers.me import _apply_withdrawal

        purged = _apply_withdrawal(db, u.id, consent)
        assert purged["messages"] == 2
        assert purged["sessions"] == 0
        assert db.query(Message).filter(Message.session_id == s.id).count() == 0
        # 再关统计 → stance 行也删
        consent.allow_stats = False
        db.commit()
        purged2 = _apply_withdrawal(db, u.id, consent)
        assert purged2["sessions"] == 1
        assert db.query(SessionRecord).filter(SessionRecord.user_id == u.id).count() == 0

    def test_delete_via_api(self, client, db, topic_id):
        """通过登录后的 API 无条件删除全部记录。"""
        username = "del" + uuid.uuid4().hex[:8]
        r = client.post("/api/auth/register", json={"username": username, "password": "abc123"})
        headers = {"X-Auth-Token": r.json()["token"]}
        u = db.query(User).filter(User.username == username).first()
        make_finished_session(db, u, topic_id)
        d = client.delete("/api/me/records", headers=headers)
        assert d.status_code == 200
        assert d.json()["deleted"]["sessions"] == 1
        sid = db.query(SessionRecord).filter(SessionRecord.user_id == u.id).count()
        assert sid == 0


class TestStatistics:
    def test_threshold_and_group_by_age(self, client, db, topic_id):
        # 3 个年龄段用户（分组统计需登录后查看）
        viewer = register_user(client)
        for i, age in enumerate(["18-22", "23-30", "23-30"]):
            u = make_user(db, age_group=age)
            make_finished_session(
                db, u, topic_id,
                final="support" if i % 2 == 0 else "oppose",
                changed=False,
                certainty="more_certain" if i == 0 else "no_change",
            )
        db.commit()
        dist = aggregates.topic_distribution(db, topic_id)
        assert dist["overall"]["threshold_met"] is False
        assert dist["overall"]["n"] >= 3
        assert dist["overall"]["certainty"]["more_certain"] >= 1

        api = client.get(
            f"/api/stats/topics/{topic_id}?group_by=age_group", headers=viewer["headers"]
        ).json()
        assert "groups" in api
        group_names = [g["group"] for g in api["groups"]]
        assert "23-30" in group_names

    def test_group_requires_login(self, client, topic_id):
        r = client.get(f"/api/stats/topics/{topic_id}?group_by=age_group")
        assert r.status_code == 401

    def test_profile_title_and_metrics(self, db, topic_id):
        u = make_user(db)
        make_finished_session(db, u, topic_id, initial="support", final="oppose", changed=True)
        make_finished_session(db, u, topic_id, initial="support", final="support", changed=False, certainty="more_certain")
        profile = aggregates.personal_profile(db, u.id)
        assert profile["participated"] == 2
        assert profile["switched"] == 1
        assert profile["certainty_recorded"] == 1
        assert profile["certainty_rate"] == 1.0
        assert profile["title"]

    def test_weekly_includes_certainty(self, db, topic_id):
        u = make_user(db)
        make_finished_session(db, u, topic_id, final="support", changed=False, certainty="understand_other")
        weekly = aggregates.weekly_report(db, u.id)
        assert weekly["participated"] == 1
        assert weekly["certainty_understand"] == 1

    def test_after_debate_distribution_defaults_to_initial_and_gender_group(self, client, db):
        """辩论后立场分布：未辩论者沿用初始立场；性别分组时未披露者不计入。"""
        from app.models import Topic

        topic_id = "t-" + uuid.uuid4().hex[:8]
        db.add(Topic(id=topic_id, title="测试议题", summary="s", context="c", question="q",
                     options=[{"key": "support", "label": "支持"}, {"key": "oppose", "label": "反对"}]))
        db.commit()
        viewer = register_user(client)
        # 甲：初始 support，未参与辩论 → 辩论后按 support 计
        jia = make_user(db, age_group="23-30")
        jia.gender = "female"
        make_finished_session(db, jia, topic_id, initial="support", final="oppose", changed=True)
        # 乙：初始 oppose，参与过一次辩论并把辩论后立场记为 support
        yi = make_user(db, age_group="23-30")
        yi.gender = "male"
        make_finished_session(db, yi, topic_id, initial="oppose", final="oppose", changed=False)
        # 丙：未披露性别 → 不进入性别分组
        bing = make_user(db)
        make_finished_session(db, bing, topic_id, initial="support", final="support", changed=False)
        db.commit()

        d = __import__("app.models", fromlist=["Debate"]).Debate(
            id=uuid.uuid4().hex[:20], topic_id=topic_id, mode="human", status="finished",
            max_rounds=3, finished_at=utcnow(),
        )
        db.add(d)
        db.flush()
        from app.models import DebateParticipant

        db.add(DebateParticipant(debate_id=d.id, side="A", kind="user", user_id=yi.id, nickname="乙", stance="oppose", stance_after="support"))
        db.add(DebateParticipant(debate_id=d.id, side="B", kind="user", user_id=jia.id, nickname="甲", stance="support", stance_after=""))
        db.commit()

        dist = aggregates.topic_distribution(db, topic_id)
        # 甲（初始 support、未记录辩论后立场）→ support；乙（辩论后 support）→ support；丙（未辩论）→ support
        assert dist["overall"]["final"]["support"] == 3
        assert "oppose" not in dist["overall"]["final"]

        api = client.get(f"/api/stats/topics/{topic_id}?group_by=gender", headers=viewer["headers"]).json()
        names = {g["group"] for g in api["groups"]}
        assert "male" in names and "female" in names
        # 丙未披露性别，不进入分组
        assert sum(g["n"] for g in api["groups"]) == 2
        # hint 已移除
        assert "hint" not in api["overall"]

    def test_detail_stats_periods_and_opponent_switch(self, db, topic_id):
        u = make_user(db)
        make_finished_session(db, u, topic_id, initial="support", final="oppose", changed=True)
        db.commit()
        d = aggregates.detail_stats(db, u.id, "all")
        assert d["period"] == "all"
        assert d["sessions_finished"] == 1
        assert d["switched"] == 1 and d["switched_denominator"] == 1
        assert d["opponent_switched_denominator"] == 0
        assert set(d) >= {"topics_joined", "debates_finished", "opinions_posted", "minority"}

    def test_stance_trail_merges_adjacent_and_keeps_order(self, db):
        from app.models import Debate, DebateParticipant

        tid = "t-" + uuid.uuid4().hex[:8]
        db.add(__import__("app.models", fromlist=["Topic"]).Topic(
            id=tid, title="轨迹", summary="s", context="c", question="q",
            options=[{"key": "support", "label": "支持"}, {"key": "oppose", "label": "反对"}]))
        u = make_user(db)
        s = make_finished_session(db, u, tid, initial="support", final="support", changed=False)
        for i, (stance, after) in enumerate([("support", "oppose"), ("oppose", "support")]):
            d = Debate(id=uuid.uuid4().hex[:20], topic_id=tid, mode="agent", status="finished", max_rounds=0)
            db.add(d); db.flush()
            db.add(DebateParticipant(debate_id=d.id, side="A", kind="user", user_id=u.id, nickname="x", stance=stance, stance_after=after))
        db.commit()
        hist = aggregates.my_sessions_history(db, u.id)
        assert hist[0]["trail"] == ["support", "oppose", "support"]
