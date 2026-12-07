"""pytest 共享夹具（v2：账户体系）。

在导入 app 之前设置环境：临时 SQLite 数据库、关闭模型调用（降级模式）。
测试内通过 register_user() 创建账户；本会话第一个注册的用户自动成为管理员。
"""

from __future__ import annotations

import os
import sys
import tempfile
import uuid
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent / "backend"
sys.path.insert(0, str(BACKEND_DIR))

_TMP = tempfile.mkdtemp(prefix="media_agent_test_")
os.environ["DATABASE_URL"] = f"sqlite:///{_TMP}/test.db"
os.environ["MODEL_API_KEY"] = ""  # 降级模式：使用议题预设脚本
# 测试只用自带夹具，不依赖 content/topics 的实际议题（内容分支可独立演进）
os.environ["CONTENT_DIR"] = str(Path(__file__).resolve().parent / "fixtures" / "topics")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402
from app import models  # noqa: E402,F401  确保模型注册


@pytest.fixture(scope="session")
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture()
def db():
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


def register_user(client: TestClient, username: str | None = None, nickname: str = "") -> dict:
    """注册并登录一个用户；返回 {token, user, headers}。

    整个测试会话中第一个注册的用户自动成为管理员。
    """
    username = username or f"u{uuid.uuid4().hex[:10]}"
    r = client.post(
        "/api/auth/register",
        json={"username": username, "password": "pass123456", "nickname": nickname},
    )
    assert r.status_code == 201, r.text
    body = r.json()
    return {
        "token": body["token"],
        "user": body["user"],
        "headers": {"X-Auth-Token": body["token"]},
        "is_admin": body["user"]["is_admin"],
    }


@pytest.fixture(scope="session")
def admin(client):
    """会话中第一个注册的用户 = 管理员。"""
    return register_user(client, username="admin001", nickname="管理员")


@pytest.fixture(scope="session")
def seeded_topics(client, admin):
    """应用启动种子加载的议题；返回 {id: payload}。"""
    topics = client.get("/api/topics").json()
    return {t["id"]: t for t in topics}


# 夹具议题：fx-binary（support/oppose，新 schema）、fx-triple（三立场）、fx-legacy（旧 schema）
TOPIC = "fx-binary"


def unique_username(prefix: str = "u") -> str:
    return f"{prefix}{uuid.uuid4().hex[:10]}"


def clean_lobby_fixture(db):
    from app.models import LobbyEntry

    db.query(LobbyEntry).filter(LobbyEntry.status == "waiting").delete(synchronize_session=False)
    db.commit()
