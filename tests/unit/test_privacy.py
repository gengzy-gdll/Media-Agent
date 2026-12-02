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
    db.add(Consent(user_id=u.id, allow_history=True, allow_weekly=True, allow_stats=True))  # 已同意全部权限的用户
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
    def test_default_closed_not_counted(self, client, db, topic_id):
        """v3：数据权限默认关闭——未同意时判断不计入群体统计。"""
        u = make_user(db)
        c = db.get(Consent, u.id)
        c.allow_history = False
        c.allow_stats = False
        c.allow_weekly = False
        db.commit()
        s = make_finished_session(db, u, topic_id)
        assert s.id not in aggregates.consented_session_ids(db)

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
