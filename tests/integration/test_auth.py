"""集成测试：注册/登录/管理员机制/个人资料/设置/通知。"""

from __future__ import annotations

from tests.conftest import register_user, unique_username


class TestAuth:
    def test_first_user_is_admin(self, client):
        """整个测试会话的第一个注册用户（admin fixture）是管理员。"""
        u = register_user(client)  # 此刻 admin fixture 已注册，因此不是第一个
        assert u["is_admin"] is False
        admin_headers = {"X-Auth-Token": None}
        # 直接用登录接口验证 admin001 是管理员
        r = client.post("/api/auth/login", json={"username": "admin001", "password": "pass123456"})
        assert r.status_code == 200
        assert r.json()["user"]["is_admin"] is True

    def test_register_login_logout_flow(self, client):
        username = unique_username()
        r = client.post(
            "/api/auth/register",
            json={"username": username, "password": "secret66", "nickname": "小紫"},
        )
        assert r.status_code == 201
        body = r.json()
        assert body["user"]["nickname"] == "小紫"
        assert body["user"]["is_admin"] is False
        headers = {"X-Auth-Token": body["token"]}

        me = client.get("/api/auth/me", headers=headers)
        assert me.status_code == 200
        assert me.json()["username"] == username
        assert me.json()["unread_notifications"] == 0

        lo = client.post("/api/auth/logout", headers=headers)
        assert lo.status_code == 200
        assert client.get("/api/auth/me", headers=headers).status_code == 401

    def test_duplicate_username_rejected(self, client):
        username = unique_username()
        r1 = client.post("/api/auth/register", json={"username": username, "password": "abc123"})
        assert r1.status_code == 201
        r2 = client.post("/api/auth/register", json={"username": username, "password": "abc123"})
        assert r2.status_code == 409

    def test_login_wrong_password(self, client):
        username = unique_username()
        client.post("/api/auth/register", json={"username": username, "password": "right1"})
        r = client.post("/api/auth/login", json={"username": username, "password": "wrong!"})
        assert r.status_code == 401

    def test_register_validation(self, client):
        assert client.post(
            "/api/auth/register", json={"username": "ab", "password": "abc123"}
        ).status_code == 422
        assert client.post(
            "/api/auth/register", json={"username": "中文名字!", "password": "abc123"}
        ).status_code == 422
        assert client.post(
            "/api/auth/register", json={"username": unique_username(), "password": "12345"}
        ).status_code == 422

    def test_participation_requires_login(self, client, seeded_topics):
        topic_id = "fx-binary"
        assert client.post("/api/sessions", json={"topic_id": topic_id}).status_code == 401
        assert client.post(
            "/api/debates", json={"topic_id": topic_id, "mode": "agent", "stance": "support"}
        ).status_code == 401
        assert client.post(
            f"/api/topics/{topic_id}/opinions", json={"content": "hi"}
        ).status_code == 401
        assert client.get("/api/stats/me").status_code == 401

    def test_browsing_public(self, client, seeded_topics):
        topic_id = "fx-binary"
        assert client.get("/api/topics").status_code == 200
        assert client.get(f"/api/topics/{topic_id}").status_code == 200
        assert client.get(f"/api/statistics/{topic_id}").status_code == 200
        assert client.get(f"/api/stats/topics/{topic_id}").status_code == 200


class TestProfileAndSettings:
    def test_profile_update_and_age_validation(self, client):
        u = register_user(client)
        r = client.patch(
            "/api/me/profile",
            json={"nickname": "晨星", "age": 27, "bio": "喜欢追问边界的人"},
            headers=u["headers"],
        )
        assert r.status_code == 200
        assert r.json()["nickname"] == "晨星"
        assert r.json()["age"] == 27
        assert r.json()["age_group"] == "25-40"  # 由精确年龄推导
        bad = client.patch("/api/me/profile", json={"age": 999}, headers=u["headers"])
        assert bad.status_code == 422
        bad_group = client.patch("/api/me/profile", json={"age_group": "99+"}, headers=u["headers"])
        assert bad_group.status_code == 422

    def test_settings_default_closed(self, client):
        u = register_user(client)
        r = client.get("/api/me/settings", headers=u["headers"])
        body = r.json()
        assert body["allow_history"] is False
        assert body["allow_stats"] is False
        assert body["allow_weekly"] is False

    def test_close_settings_purges(self, client, seeded_topics):
        u = register_user(client)
        topic_id = "fx-binary"
        # 先开启历史与统计授权（模拟用户点进页面同意）
        client.patch("/api/me/settings", json={"allow_history": True, "allow_stats": True}, headers=u["headers"])
        sid = client.post("/api/sessions", json={"topic_id": topic_id}, headers=u["headers"]).json()["id"]
        client.post(
            f"/api/sessions/{sid}/judgment", json={"stance": "support", "reason": "效率优先"},
            headers=u["headers"],
        )
        f = client.post(f"/api/sessions/{sid}/finish", headers=u["headers"])
        assert f.json()["retention"]["history_saved"] is True
        # 关闭历史与统计 → 文本与判断记录立即清理，不再计入群体统计
        r = client.patch("/api/me/settings", json={"allow_history": False, "allow_stats": False}, headers=u["headers"])
        assert r.status_code == 200
        assert r.json()["settings"]["allow_history"] is False
        assert r.json()["settings"]["allow_stats"] is False
        assert r.json()["purged"]["messages"] >= 1
        assert r.json()["purged"]["sessions"] == 1
        # 未开启统计授权时观点墙分享被程序拒绝
        r2 = client.post(
            f"/api/topics/{topic_id}/opinions", json={"content": "我的观点"},
            headers=u["headers"],
        )
        assert r2.status_code == 422

    def test_notifications_flow(self, client, seeded_topics):
        """匹配成功应产生通知；全部已读后未读数归零。"""
        topic_id = "fx-binary"
        a = register_user(client)
        b = register_user(client)
        r_a = client.post(
            "/api/debates",
            json={"topic_id": topic_id, "mode": "human", "stance": "support", "nickname": "甲"},
            headers=a["headers"],
        )
        if r_a.json()["status"] == "waiting":
            r_b = client.post(
                "/api/debates",
                json={"topic_id": topic_id, "mode": "human", "stance": "oppose", "nickname": "乙"},
                headers=b["headers"],
            )
            assert r_b.json()["status"] == "matched"
            for u in (a, b):
                n = client.get("/api/me/notifications", headers=u["headers"]).json()
                assert n["unread"] >= 1
                assert any(item["type"] == "match" for item in n["items"])
                rd = client.post("/api/me/notifications/read", json={"all": True}, headers=u["headers"])
                assert rd.json()["unread"] == 0
        else:
            assert r_a.json()["status"] == "matched"  # 与遗留队列匹配
