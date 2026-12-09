"""单元测试：数据权限（默认开放、关闭清理、删除）与统计门槛/分组。"""

from __future__ import annotations

import uuid

import pytest

from app import aggregates
from app.models import Consent, Message, SessionRecord, Topic, User, utcnow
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
    return "fx-binary"


def clone_topic(db, base: str = "fx-binary") -> str:
    """统计测试用独立议题，避免全库共享计数互相污染。"""
    src = db.get(Topic, base)
    tid = "stats-" + uuid.uuid4().hex[:8]
    db.add(Topic(id=tid, title=src.title, domain=src.domain, summary=src.summary,
                 context=src.context, claims=list(src.claims), options=list(src.options),
                 challenge_groups=list(src.challenge_groups), status="published"))
    db.commit()
    return tid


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
        # stats-v1：不足门槛时只给桶，不给精确人数、切换数、少数人数与笃定度
        overall = dist["overall"]
        assert overall["threshold_met"] is False
        assert overall["n"] is None and overall["n_bucket"] == "<10"
        for key in ("switched", "no_judgment", "minority_count"):
            assert overall[key] is None
        assert overall["certainty"] == {}

        api = client.get(
            f"/api/stats/topics/{topic_id}?group_by=age_group", headers=viewer["headers"]
        ).json()
        assert {k: v for k, v in api["overall"].items() if k != "hint"} == overall
        assert [g["group"] for g in api["groups"]]  # 分组骨架可以有
        for g in api["groups"]:
            # 但每组都只给桶，不给人数与百分比（避免按组相减反推）
            assert g["n"] is None and g["n_bucket"] == "<10" and g["suppressed"] is True

    def test_stats_v1_suppression_with_enough_samples(self, client, db, topic_id):
        """n≥10：给出格子百分比；极小格被互补抑制，顶层精确数一并隐藏。"""
        viewer = register_user(client)
        topic_id = clone_topic(db)
        for i in range(12):
            u = make_user(db, age_group="23-30" if i < 8 else "18-22")
            make_finished_session(
                db, u, topic_id,
                initial="support",
                final="support" if i < 10 else "oppose",
                changed=i >= 10,
            )
        db.commit()
        api = client.get(
            f"/api/stats/topics/{topic_id}?group_by=age_group", headers=viewer["headers"]
        ).json()
        overall = api["overall"]
        assert overall["threshold_met"] is True and overall["n"] == 12
        assert overall["n_bucket"] is None
        # opposed 只有 2 人（0<2<3）：必须与最小的另一格一起被抑制
        final_cells = {c["id"]: c for c in overall["groups"]["final"]["cells"]}
        assert final_cells["oppose"]["suppressed"] is True
        assert final_cells["oppose"]["percent"] is None
        assert sum(1 for c in final_cells.values() if c["suppressed"]) >= 2
        group_names = [g["group"] for g in api["groups"]]
        assert group_names == ["18-22", "23-30"]

    def test_top_level_exact_numbers_suppressed_for_small_cells(self, client, db, topic_id):
        """顶层 switched / minority_count 不能用于反推被隐藏的格子。"""
        viewer = register_user(client)
        topic_id = clone_topic(db)
        for i in range(10):
            u = make_user(db, age_group="23-30")
            make_finished_session(
                db, u, topic_id, initial="support",
                final="oppose" if i == 0 else "support", changed=i == 0,
            )
        db.commit()
        overall = client.get(
            f"/api/stats/topics/{topic_id}", headers=viewer["headers"]
        ).json()["overall"]
        assert overall["threshold_met"] is True
        assert overall["switched"] is None and overall["minority_count"] is None

    def test_top_level_exact_numbers_suppressed_for_partially_hidden_group(self, client, db, topic_id):
        """n≥10 但只有部分格子被隐藏时，组 suppressed 仍为 false，顶层精确数也不能泄露。

        复现前端回放场景：n=20，初始/最终均为 support 12 / oppose 1 / undecided 7，
        其中 oppose 与 undecided 被互补抑制隐藏，switched=10 会直接暴露隐藏格的差值。
        """
        viewer = register_user(client)
        topic_id = clone_topic(db)
        plan = [
            ("support", "support", False, 7),
            ("support", None, True, 5),      # support → 暂不判断
            ("undecided", "support", True, 5),  # 暂不判断 → support
            ("undecided", None, False, 2),
            ("oppose", "oppose", False, 1),
        ]
        for initial, final, changed, times in plan:
            for _ in range(times):
                make_finished_session(
                    db, make_user(db), topic_id,
                    initial=initial, final=final, changed=changed,
                )
        db.commit()
        overall = client.get(
            f"/api/stats/topics/{topic_id}", headers=viewer["headers"]
        ).json()["overall"]
        assert overall["threshold_met"] is True and overall["n"] == 20
        final_group = overall["groups"]["final"]
        hidden = [c["id"] for c in final_group["cells"] if c["suppressed"]]
        # 只藏了部分格子，组本身并不整体抑制——这正是旧实现的漏点
        assert final_group["suppressed"] is False
        assert hidden == ["oppose", "undecided"]
        assert overall["switched"] is None
        assert overall["no_judgment"] is None
        assert overall["minority_count"] is None
        assert overall["certainty"] == {}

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
        """辩论后立场分布（after_debate）：未辩论者沿用初始立场；性别分组时未披露者不计入。
        stats-v1 抑制规则同样适用：样本不足 10 时不给人数。"""
        from app.models import DebateParticipant, Debate

        topic_id = "t-" + uuid.uuid4().hex[:8]
        db.add(Topic(id=topic_id, title="测试议题", summary="s", context="c", question="q",
                     options=[{"key": "support", "label": "支持"}, {"key": "oppose", "label": "反对"}]))
        db.commit()
        viewer = register_user(client)
        # 甲：初始 support、重新判断 oppose，未记录辩论后立场 → 辩论后按 support 计
        jia = make_user(db, age_group="23-30")
        jia.gender = "female"
        make_finished_session(db, jia, topic_id, initial="support", final="oppose", changed=True)
        # 乙：初始 oppose，参与过一次辩论并把辩论后立场记为 support
        yi = make_user(db, age_group="23-30")
        yi.gender = "male"
        make_finished_session(db, yi, topic_id, initial="oppose", final="oppose", changed=False)
        # 丙及另外 9 人：未披露性别、未辩论 → 沿用初始 support
        for _ in range(10):
            make_finished_session(db, make_user(db), topic_id, initial="support", final="support", changed=False)
        db.commit()

        d = Debate(id=uuid.uuid4().hex[:20], topic_id=topic_id, mode="human", status="finished",
                   max_rounds=3, finished_at=utcnow())
        db.add(d)
        db.flush()
        db.add(DebateParticipant(debate_id=d.id, side="A", kind="user", user_id=yi.id, nickname="乙", stance="oppose", stance_after="support"))
        db.add(DebateParticipant(debate_id=d.id, side="B", kind="user", user_id=jia.id, nickname="甲", stance="support", stance_after=""))
        db.commit()

        dist = aggregates.topic_distribution(db, topic_id)
        after = {c["id"]: c for c in dist["overall"]["groups"]["after_debate"]["cells"]}
        assert after["support"]["percent"] == 100
        # 会话最终立场（重新判断）仍单独统计：甲、乙为 oppose（2 人 < 3，被抑制）
        final = {c["id"]: c for c in dist["overall"]["groups"]["final"]["cells"]}
        assert final["oppose"]["suppressed"] is True

        api = client.get(f"/api/stats/topics/{topic_id}?group_by=gender", headers=viewer["headers"]).json()
        groups = {g["group"]: g for g in api["groups"]}
        # 未披露性别者不进入分组；分组样本不足，只给桶
        assert set(groups) == {"male", "female"}
        assert all(g["n"] is None and g["n_bucket"] == "<10" for g in groups.values())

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
