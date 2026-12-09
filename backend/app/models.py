"""数据模型（v2：账户体系 + 两立场 + 笃定度 + 通知）。

隐私设计（docs/ETHICS.md，v3 起按用户新决策调整）：
- 数据权限【默认关闭】，用户点进对应页面时分别同意开启（历史 / 统计 / 周报）；
  可随时关闭，关闭即删除对应数据；另有无条件删除全部记录的入口。
- 辩论消息仅在所有人类参与方都保留历史授权时保存。
- 年龄段为可选字段，分组统计仅在样本达标时展示。
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column

from .database import Base


def utcnow() -> datetime:
    return datetime.now(UTC)


class User(Base):
    """用户账户。首位注册的用户自动成为管理员。"""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(200))
    salt: Mapped[str] = mapped_column(String(64))
    nickname: Mapped[str] = mapped_column(String(40), default="")
    age: Mapped[int | None] = mapped_column(Integer, nullable=True)  # 精确年龄，可选；用于分组统计
    age_group: Mapped[str] = mapped_column(String(16), default="")  # 由 age 推导的统计分组
    gender: Mapped[str] = mapped_column(String(16), default="")  # male|female|other，可选
    bio: Mapped[str] = mapped_column(String(200), default="")
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    # 消息提醒偏好
    notify_match: Mapped[bool] = mapped_column(Boolean, default=True)
    notify_turn: Mapped[bool] = mapped_column(Boolean, default=True)
    notify_topic: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class AuthToken(Base):
    __tablename__ = "auth_tokens"

    token: Mapped[str] = mapped_column(String(80), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime)


class Consent(Base):
    """数据权限（默认关闭，按页面分别同意开启；关闭即清理对应数据）。"""

    __tablename__ = "consents"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    allow_history: Mapped[bool] = mapped_column(Boolean, default=False)
    allow_weekly: Mapped[bool] = mapped_column(Boolean, default=False)
    allow_stats: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class Topic(Base):
    """议题。status 决定可见性：draft 不出现在用户端，offline 不接受新会话。"""

    __tablename__ = "topics"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    title: Mapped[str] = mapped_column(String(200))
    domain: Mapped[str] = mapped_column(String(32), default="ai")  # ai | tech | society | daily
    summary: Mapped[str] = mapped_column(String(300), default="")
    context: Mapped[str] = mapped_column(Text, default="")
    question: Mapped[str] = mapped_column(Text, default="")  # 核心伦理问题（价值判断栏）
    epigraph: Mapped[str] = mapped_column(String(200), default="")  # 议题引言（艺术感）
    # 核验状态下沉到单条 claim（详见 topic_loader 的伦理硬约束）
    claims: Mapped[list] = mapped_column(JSON, default=list)
    # 预写挑战素材，按分组组织：澄清 / 反方 / 条件变化
    challenge_groups: Mapped[list] = mapped_column(JSON, default=list)
    judgment_prompt: Mapped[str] = mapped_column(Text, default="")
    stakeholders: Mapped[list] = mapped_column(JSON, default=list)  # [{"role", "interest"}]
    options: Mapped[list] = mapped_column(JSON, default=list)
    stance_opposites: Mapped[dict] = mapped_column(JSON, default=dict)
    consideration_dimensions: Mapped[list] = mapped_column(JSON, default=list)  # 影响判断的考虑维度
    feedback_note: Mapped[str] = mapped_column(Text, default="")  # 反馈页固定提示
    related_reading: Mapped[list] = mapped_column(JSON, default=list)
    related_topic_ids: Mapped[list] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(16), default="draft")  # draft|published|offline
    version: Mapped[int] = mapped_column(Integer, default=1)
    reviewer: Mapped[str] = mapped_column(String(100), default="")
    review_note: Mapped[str] = mapped_column(Text, default="")
    offline_reason: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class Source(Base):
    """议题来源。核验状态已下沉到单条 claim（claims[].verification），
    此处不再表达“整条来源是否可信”。verified 列仅为旧库兼容保留，接口不再暴露。"""

    __tablename__ = "sources"

    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    topic_id: Mapped[str] = mapped_column(ForeignKey("topics.id"), index=True)
    title: Mapped[str] = mapped_column(String(300))
    url: Mapped[str] = mapped_column(String(600), default="")
    source_type: Mapped[str] = mapped_column(String(32), default="news")  # official|news|paper|report|opinion
    publisher: Mapped[str] = mapped_column(String(200), default="")
    published_at: Mapped[str] = mapped_column(String(32), default="")
    language: Mapped[str] = mapped_column(String(16), default="")
    verified: Mapped[bool] = mapped_column(Boolean, default=False)  # 已废弃：仅为旧库兼容
    checked_at: Mapped[str] = mapped_column(String(32), default="")
    note: Mapped[str] = mapped_column(String(300), default="")


class SessionRecord(Base):
    """一次引导式判断会话（人 vs Agent 状态机）。finished 后按数据权限清理。"""

    __tablename__ = "sessions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    topic_id: Mapped[str] = mapped_column(ForeignKey("topics.id"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    state: Mapped[str] = mapped_column(String(32), default="initial_judgment")
    initial_stance: Mapped[str] = mapped_column(String(32), default="")
    initial_reason: Mapped[str] = mapped_column(Text, default="")
    final_stance: Mapped[str] = mapped_column(String(32), default="")
    final_reason: Mapped[str] = mapped_column(Text, default="")
    changed: Mapped[bool] = mapped_column(Boolean, default=False)
    # 立场不变时的支持程度变化：more_certain | no_change | understand_other
    certainty_shift: Mapped[str] = mapped_column(String(32), default="")
    intensity: Mapped[str] = mapped_column(String(16), default="balanced")
    max_rounds: Mapped[int] = mapped_column(Integer, default=3)
    rounds_used: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    kept: Mapped[bool] = mapped_column(Boolean, default=False)


class Message(Base):
    """会话消息。会话结束/删除时按数据权限清理。"""

    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("sessions.id"), index=True)
    role: Mapped[str] = mapped_column(String(16))  # user|agent|note
    content: Mapped[str] = mapped_column(Text)
    state: Mapped[str] = mapped_column(String(32), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Debate(Base):
    """小型观点辩论房间：mode=agent（人机）或 human（人与人匹配）。"""

    __tablename__ = "debates"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    topic_id: Mapped[str] = mapped_column(ForeignKey("topics.id"), index=True)
    mode: Mapped[str] = mapped_column(String(16))  # agent|human
    status: Mapped[str] = mapped_column(String(16), default="active")  # active|finished|cancelled
    intensity: Mapped[str] = mapped_column(String(16), default="balanced")
    max_rounds: Mapped[int] = mapped_column(Integer, default=3)
    end_reason: Mapped[str] = mapped_column(String(32), default="")
    # 时限：到 deadline 即自动结束（end_reason=timeout）。人机 30h，人人默认 10 分钟，可申请延长。
    deadline: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    extension_request: Mapped[dict] = mapped_column(JSON, default=dict)  # {"side","minutes"} 待对手确认
    messages_purged: Mapped[bool] = mapped_column(Boolean, default=False)  # 结束后因权限未保留发言
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class DebateParticipant(Base):
    __tablename__ = "debate_participants"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    debate_id: Mapped[str] = mapped_column(ForeignKey("debates.id"), index=True)
    side: Mapped[str] = mapped_column(String(2))  # A|B
    kind: Mapped[str] = mapped_column(String(8))  # user|agent
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)  # Agent 为空
    nickname: Mapped[str] = mapped_column(String(40), default="")
    stance: Mapped[str] = mapped_column(String(32), default="")
    stance_after: Mapped[str] = mapped_column(String(32), default="")
    certainty_after: Mapped[str] = mapped_column(String(32), default="")  # 立场不变时的程度变化
    finished: Mapped[bool] = mapped_column(Boolean, default=False)


class DebateMessage(Base):
    """辩论消息。结束/删除时按双方数据权限清理（仅双方都保留历史才保存）。"""

    __tablename__ = "debate_messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    debate_id: Mapped[str] = mapped_column(ForeignKey("debates.id"), index=True)
    side: Mapped[str] = mapped_column(String(2))  # A|B
    kind: Mapped[str] = mapped_column(String(8))  # user|agent
    content: Mapped[str] = mapped_column(Text)
    round_no: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class LobbyEntry(Base):
    """人 vs 人 匹配排队条目。"""

    __tablename__ = "lobby"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    topic_id: Mapped[str] = mapped_column(ForeignKey("topics.id"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    nickname: Mapped[str] = mapped_column(String(40), default="")
    stance: Mapped[str] = mapped_column(String(32), default="")
    status: Mapped[str] = mapped_column(String(16), default="waiting")  # waiting|matched|cancelled
    debate_id: Mapped[str] = mapped_column(String(64), default="")
    joined_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Opinion(Base):
    """观点墙：用户自愿分享的核心观点。"""

    __tablename__ = "opinions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    topic_id: Mapped[str] = mapped_column(ForeignKey("topics.id"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    content: Mapped[str] = mapped_column(Text)
    likes: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(16), default="visible")  # visible|hidden
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Notification(Base):
    """站内通知：匹配成功 / 轮到你发言 / 新议题上线 / 辩论被结束。"""

    __tablename__ = "notifications"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    type: Mapped[str] = mapped_column(String(16))  # match|turn|topic|debate_end
    title: Mapped[str] = mapped_column(String(120), default="")
    content: Mapped[str] = mapped_column(String(300), default="")
    ref_id: Mapped[str] = mapped_column(String(80), default="")  # 跳转目标（如 debate_id）
    read: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ReviewLog(Base):
    """议题审核与下线记录（责任维度：可追溯）。"""

    __tablename__ = "review_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    topic_id: Mapped[str] = mapped_column(String(64), index=True)
    action: Mapped[str] = mapped_column(String(16))  # create|publish|offline|hide_opinion
    reviewer: Mapped[str] = mapped_column(String(100), default="")
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
