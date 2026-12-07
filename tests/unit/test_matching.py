"""单元/集成测试：辩论匹配（人 vs 人、人 vs Agent）、轮次、笃定度追问与结束规则。"""

from __future__ import annotations

import uuid

import pytest

from tests.conftest import clean_lobby_fixture, register_user


@pytest.fixture()
def clean_lobby(db):
    clean_lobby_fixture(db)
    yield


class TestAgentDebate:
    def test_agent_debate_flow_and_round_cap(self, client, seeded_topics):
        topic_id = next(iter(seeded_topics.keys()))
        u = register_user(client)
        r = client.post(
            "/api/debates",
            json={
                "topic_id": topic_id,
                "mode": "agent",
                "stance": "support",
                "intensity": "sharp",
                "max_rounds": 2,
            },
            headers=u["headers"],
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["status"] == "active"
        debate = body["debate"]
        assert debate["mode"] == "agent"
        assert debate["viewer_side"] == "A"
        agent_part = next(p for p in debate["participants"] if p["kind"] == "agent")
        assert agent_part["stance"] == "oppose"
        # 人机辩论不设轮数上限：即使请求里带 max_rounds，也由用户决定何时结束
        assert debate["max_rounds"] == 0
        did = debate["id"]

        m1 = client.post(f"/api/debates/{did}/messages", json={"content": "效率是首要的"}, headers=u["headers"])
        assert m1.status_code == 200, m1.text
        d1 = m1.json()
        assert len(d1["messages"]) == 2
        assert d1["messages"][-1]["kind"] == "agent"
        assert d1["turn_side"] == "A"

        m2 = client.post(f"/api/debates/{did}/messages", json={"content": "复核可以兜底"}, headers=u["headers"])
        assert m2.status_code == 200
        m3 = client.post(f"/api/debates/{did}/messages", json={"content": "还想继续"}, headers=u["headers"])
        assert m3.status_code == 200, m3.text
        assert len(m3.json()["messages"]) == 6

        f = client.post(f"/api/debates/{did}/finish", json={}, headers=u["headers"])
        assert f.status_code == 200
        assert f.json()["status"] == "finished"
        assert f.json()["end_reason"] == "user"

        # 辩论后立场：改变立场 → 不需要程度
        s_change = client.post(
            f"/api/debates/{did}/stance-after", json={"stance": "oppose"}, headers=u["headers"]
        )
        assert s_change.status_code == 200
        assert s_change.json()["certainty_after"] == ""

    def test_stance_after_same_requires_certainty(self, client, seeded_topics):
        """立场不变 → 必须回答支持程度变化。"""
        topic_id = next(iter(seeded_topics.keys()))
        u = register_user(client)
        did = client.post(
            "/api/debates",
            json={"topic_id": topic_id, "mode": "agent", "stance": "support", "max_rounds": 1},
            headers=u["headers"],
        ).json()["debate"]["id"]
        client.post(f"/api/debates/{did}/messages", json={"content": "我坚持效率优先"}, headers=u["headers"])
        client.post(f"/api/debates/{did}/finish", json={"reason": "agreed"}, headers=u["headers"])

        same_no_certainty = client.post(
            f"/api/debates/{did}/stance-after", json={"stance": "support"}, headers=u["headers"]
        )
        assert same_no_certainty.status_code == 422
        same_ok = client.post(
            f"/api/debates/{did}/stance-after",
            json={"stance": "support", "certainty_shift": "understand_other"},
            headers=u["headers"],
        )
        assert same_ok.status_code == 200
        assert same_ok.json()["certainty_after"] == "understand_other"

    def test_debate_message_blocked_for_others(self, client, seeded_topics):
        topic_id = next(iter(seeded_topics.keys()))
        owner = register_user(client)
        r = client.post(
            "/api/debates",
            json={"topic_id": topic_id, "mode": "agent", "stance": "support", "max_rounds": 1},
            headers=owner["headers"],
        )
        did = r.json()["debate"]["id"]
        outsider = register_user(client)
        m = client.post(f"/api/debates/{did}/messages", json={"content": "我是路人"}, headers=outsider["headers"])
        assert m.status_code == 404


@pytest.mark.usefixtures("clean_lobby")
class TestHumanMatching:
    def test_matching_prefers_opposite_stance(self, client, seeded_topics):
        topic_id = next(iter(seeded_topics.keys()))
        a = register_user(client)
        b = register_user(client)
        c = register_user(client)

        rA = client.post(
            "/api/debates",
            json={"topic_id": topic_id, "mode": "human", "stance": "support", "nickname": "甲"},
            headers=a["headers"],
        )
        if rA.json()["status"] == "matched":
            return  # 与遗留队列匹配了，另测
        assert rA.json()["status"] == "waiting"
        lobbyA = rA.json()["lobby"]["id"]

        rB = client.post(
            "/api/debates",
            json={"topic_id": topic_id, "mode": "human", "stance": "support", "nickname": "乙"},
            headers=b["headers"],
        )
        if rB.json()["status"] == "matched":
            debate = rB.json()["debate"]
            assert debate["mode"] == "human"
            sides = {p["side"]: p for p in debate["participants"]}
            assert sides["A"]["nickname"] == "甲" and sides["B"]["nickname"] == "乙"
            return

        rC = client.post(
            "/api/debates",
            json={"topic_id": topic_id, "mode": "human", "stance": "oppose", "nickname": "丙"},
            headers=c["headers"],
        )
        assert rC.json()["status"] == "matched", rC.text
        debate = rC.json()["debate"]
        sides = {p["side"]: p for p in debate["participants"]}
        assert sides["A"]["nickname"] == "甲"
        assert sides["B"]["nickname"] == "丙"
        assert sides["A"]["stance"] == "support" and sides["B"]["stance"] == "oppose"

        poll = client.get(f"/api/debates/lobby/{lobbyA}", headers=a["headers"])
        assert poll.json()["status"] == "matched"
        assert poll.json()["debate"]["id"] == debate["id"]

        # 轮流规则 + 通知
        m1 = client.post(f"/api/debates/{debate['id']}/messages", json={"content": "甲的观点"}, headers=a["headers"])
        assert m1.status_code == 200
        m2 = client.post(f"/api/debates/{debate['id']}/messages", json={"content": "甲想连发"}, headers=a["headers"])
        assert m2.status_code == 409
        m3 = client.post(f"/api/debates/{debate['id']}/messages", json={"content": "丙回击"}, headers=c["headers"])
        assert m3.status_code == 200
        # 甲应收到“轮到你发言”的通知
        n = client.get("/api/me/notifications", headers=a["headers"]).json()
        assert any(item["type"] == "turn" for item in n["items"])
        f = client.post(f"/api/debates/{debate['id']}/finish", json={"reason": "agreed"}, headers=a["headers"])
        assert f.status_code == 200
        # 对方收到结束通知
        n2 = client.get("/api/me/notifications", headers=c["headers"]).json()
        assert any(item["type"] == "debate_end" for item in n2["items"])

    def test_same_user_cannot_match_itself(self, client, seeded_topics):
        topic_id = next(iter(seeded_topics.keys()))
        u = register_user(client)
        r1 = client.post(
            "/api/debates",
            json={"topic_id": topic_id, "mode": "human", "stance": "support"},
            headers=u["headers"],
        )
        if r1.json()["status"] != "waiting":
            return
        assert r1.json()["status"] == "waiting"
        r2 = client.post(
            "/api/debates",
            json={"topic_id": topic_id, "mode": "human", "stance": "oppose"},
            headers=u["headers"],
        )
        assert r2.json()["status"] == "waiting"

    def test_lobby_cancel_and_convert_to_agent(self, client, seeded_topics):
        topic_id = next(iter(seeded_topics.keys()))
        u = register_user(client)
        r = client.post(
            "/api/debates",
            json={"topic_id": topic_id, "mode": "human", "stance": "support", "nickname": "等不及了"},
            headers=u["headers"],
        )
        if r.json()["status"] != "waiting":
            return
        lobby_id = r.json()["lobby"]["id"]
        conv = client.post(
            f"/api/debates/lobby/{lobby_id}/to-agent",
            json={"intensity": "gentle", "max_rounds": 2},
            headers=u["headers"],
        )
        assert conv.status_code == 200
        debate = conv.json()["debate"]
        assert debate["mode"] == "agent"
        assert debate["intensity"] == "gentle"
        again = client.post(f"/api/debates/lobby/{lobby_id}/to-agent", json={}, headers=u["headers"])
        assert again.status_code == 409

    def test_lobby_cancel(self, client, seeded_topics):
        topic_id = next(iter(seeded_topics.keys()))
        u = register_user(client)
        r = client.post(
            "/api/debates",
            json={"topic_id": topic_id, "mode": "human", "stance": "oppose"},
            headers=u["headers"],
        )
        if r.json()["status"] != "waiting":
            return
        lobby_id = r.json()["lobby"]["id"]
        c = client.delete(f"/api/debates/lobby/{lobby_id}", headers=u["headers"])
        assert c.status_code == 200
        p = client.get(f"/api/debates/lobby/{lobby_id}", headers=u["headers"])
        assert p.json()["status"] == "cancelled"


@pytest.mark.usefixtures("clean_lobby")
class TestDebateDeadline:
    """辩论时限：人机 30h；人人默认 10 分钟，剩余 ≤2 分钟可申请延长，到期立即结束。"""

    @staticmethod
    def _match_human(client, seeded_topics):
        topic_id = next(iter(seeded_topics.keys()))
        a = register_user(client)
        b = register_user(client)
        ra = client.post(
            "/api/debates",
            json={"topic_id": topic_id, "mode": "human", "stance": "support", "nickname": "甲"},
            headers=a["headers"],
        )
        assert ra.json()["status"] == "waiting", ra.text
        rb = client.post(
            "/api/debates",
            json={"topic_id": topic_id, "mode": "human", "stance": "oppose", "nickname": "乙"},
            headers=b["headers"],
        )
        assert rb.json()["status"] == "matched", rb.text
        return a, b, rb.json()["debate"]["id"]

    def test_agent_deadline_is_30_minutes(self, client, seeded_topics):
        topic_id = next(iter(seeded_topics.keys()))
        u = register_user(client)
        r = client.post(
            "/api/debates",
            json={"topic_id": topic_id, "mode": "agent", "stance": "support"},
            headers=u["headers"],
        )
        d = r.json()["debate"]
        from datetime import datetime

        delta = datetime.fromisoformat(d["deadline"]) - datetime.fromisoformat(d["server_now"])
        assert 29.9 * 60 < delta.total_seconds() < 30.1 * 60

    def test_extend_before_last_two_minutes_is_rejected(self, client, seeded_topics):
        a, b, did = self._match_human(client, seeded_topics)
        r = client.post(f"/api/debates/{did}/extend", json={"minutes": 5}, headers=a["headers"])
        assert r.status_code == 409
        assert "2 分钟" in r.json()["detail"]

    def test_extend_request_accept_and_timeout(self, client, db, seeded_topics):
        from datetime import timedelta

        from app.models import Debate, utcnow

        a, b, did = self._match_human(client, seeded_topics)
        # 把 deadline 拨到剩余 90 秒
        debate = db.get(Debate, did)
        debate.deadline = utcnow() + timedelta(seconds=90)
        db.commit()

        r = client.post(f"/api/debates/{did}/extend", json={"minutes": 5}, headers=a["headers"])
        assert r.status_code == 200 and r.json()["status"] == "requested"
        g = client.get(f"/api/debates/{did}", headers=b["headers"]).json()
        assert g["extension_request"] == {"side": "A", "minutes": 5}
        # 乙收到提醒
        n = client.get("/api/me/notifications", headers=b["headers"]).json()
        assert any("延长 5 分钟" in item["content"] for item in n["items"])

        # 同意 → deadline 顺延 5 分钟
        ans = client.post(f"/api/debates/{did}/extend/answer", json={"accept": True}, headers=b["headers"])
        assert ans.status_code == 200 and ans.json()["status"] == "accepted"
        g2 = client.get(f"/api/debates/{did}", headers=a["headers"]).json()
        assert g2["extension_request"] == {}
        from datetime import datetime

        left = datetime.fromisoformat(g2["deadline"]) - datetime.fromisoformat(g2["server_now"])
        assert 5 * 60 < left.total_seconds() < 5 * 60 + 95

        # 把 deadline 拨到过去 → 读取即结束，消息被拒
        debate = db.get(Debate, did)
        debate.deadline = utcnow() - timedelta(seconds=1)
        db.commit()
        m = client.post(f"/api/debates/{did}/messages", json={"content": "还想说"}, headers=a["headers"])
        assert m.status_code == 409 and "时间已到" in m.json()["detail"]
        g3 = client.get(f"/api/debates/{did}", headers=a["headers"]).json()
        assert g3["status"] == "finished" and g3["end_reason"] == "timeout"
        # 到期后不能再申请延长
        r2 = client.post(f"/api/debates/{did}/extend", json={"minutes": 5}, headers=a["headers"])
        assert r2.status_code == 409
