"""数据库连接与会话管理。"""

from __future__ import annotations

from collections.abc import Generator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from . import config

connect_args = {"check_same_thread": False} if config.DATABASE_URL.startswith("sqlite") else {}
engine = create_engine(config.DATABASE_URL, connect_args=connect_args, future=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)


class Base(DeclarativeBase):
    pass


def ensure_columns() -> None:
    """SQLite 轻量迁移：为已有表补上模型里新增的列（create_all 不会改已有表）。"""
    if not config.DATABASE_URL.startswith("sqlite"):
        return
    from sqlalchemy import text

    with engine.begin() as conn:
        cols = {r[1] for r in conn.execute(text("PRAGMA table_info(topics)"))}
        if cols and "question" not in cols:
            conn.execute(text("ALTER TABLE topics ADD COLUMN question TEXT DEFAULT ''"))
        cols = {r[1] for r in conn.execute(text("PRAGMA table_info(debates)"))}
        if cols and "deadline" not in cols:
            conn.execute(text("ALTER TABLE debates ADD COLUMN deadline DATETIME"))
        if cols and "extension_request" not in cols:
            conn.execute(text("ALTER TABLE debates ADD COLUMN extension_request JSON"))
        cols = {r[1] for r in conn.execute(text("PRAGMA table_info(debates)"))}
        if cols and "messages_purged" not in cols:
            conn.execute(text("ALTER TABLE debates ADD COLUMN messages_purged BOOLEAN DEFAULT 0"))
        cols = {r[1] for r in conn.execute(text("PRAGMA table_info(users)"))}
        if cols and "age" not in cols:
            conn.execute(text("ALTER TABLE users ADD COLUMN age INTEGER"))
        if cols and "gender" not in cols:
            conn.execute(text("ALTER TABLE users ADD COLUMN gender VARCHAR(16) DEFAULT ''"))


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
