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


# 轻量迁移：create_all 不会修改已存在的表，旧库在这里补齐新增列。
_ADDITIVE_COLUMNS = {
    "topics": {
        "question": "TEXT DEFAULT ''",
        "claims": "JSON",
        "challenge_groups": "JSON",
        "judgment_prompt": "TEXT DEFAULT ''",
        "consideration_dimensions": "JSON",
        "feedback_note": "TEXT DEFAULT ''",
        "related_reading": "JSON",
    },
    "sources": {
        "publisher": "VARCHAR(200) DEFAULT ''",
        "published_at": "VARCHAR(32) DEFAULT ''",
        "language": "VARCHAR(16) DEFAULT ''",
    },
    "debates": {
        "deadline": "DATETIME",
        "extension_request": "JSON",
        "messages_purged": "BOOLEAN DEFAULT 0",
    },
    "users": {
        "age": "INTEGER",
        "gender": "VARCHAR(16) DEFAULT ''",
    },
}


def ensure_schema() -> None:
    """为已有 SQLite 库补齐新增列（只加列，不改、不删）。"""
    if engine.dialect.name != "sqlite":
        return
    from sqlalchemy import inspect, text

    inspector = inspect(engine)
    with engine.begin() as conn:
        for table, columns in _ADDITIVE_COLUMNS.items():
            if table not in inspector.get_table_names():
                continue
            existing = {c["name"] for c in inspector.get_columns(table)}
            for name, ddl in columns.items():
                if name not in existing:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))


# 兼容 lsw 侧旧名
ensure_columns = ensure_schema


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
