"""统计、画像、周报与历史聚合（v2：账户体系 + 两立场 + 笃定度）。

口径：
- 群体统计只计入数据权限“统计”开启的已完成会话；
- 样本少于 STAT_MIN_SAMPLE 时不展示百分比（threshold_met=False），只输出计数；
- 分组统计（年龄段）同样受样本门槛约束，且仅统计填写了年龄段的用户；
- 个人画像/周报基于本人被保留的判断记录（历史或统计权限至少其一）。
"""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session as DBSession

from . import config
from .models import (
    Consent,
    Debate,
    DebateMessage,
    DebateParticipant,
    LobbyEntry,
    Message,
    Notification,
    Opinion,
    SessionRecord,
    Topic,
    User,
    utcnow,
)

from .debate.orchestrator import stance_label

AGE_GROUPS = ("<18", "18-25", "25-40", "40-60", "60+")
AGE_BOUNDS = ((18, "<18"), (25, "18-25"), (40, "25-40"), (60, "40-60"))


def age_group_of(age: int) -> str:
    """按精确年龄归入统计年龄段。"""
    for upper, name in AGE_BOUNDS:
        if age < upper:
            return name
    return "60+"


def migrate_age_groups(db: DBSession) -> int:
    """旧年龄段取值 → 新分组；有精确年龄的以年龄为准。"""
    legacy = {"18-22": "18-25", "23-30": "25-40", "31-45": "25-40", "46+": "60+"}
    changed = 0
    for u in db.query(User).filter(User.age_group != "").all():
        new = age_group_of(u.age) if u.age else legacy.get(u.age_group, "")
        if new and new != u.age_group:
            u.age_group = new
            changed += 1
    if changed:
        db.commit()
    return changed
GENDERS = ("male", "female", "other")
CERTAINTY_LABELS = {
    "more_certain": "更笃定自身立场",
    "no_change": "没什么变化",
    "understand_other": "更能理解对方立场",
}


def consented_session_ids(db: DBSession) -> list[str]:
    return list(
        db.execute(
            select(SessionRecord.id)
            .join(Consent, Consent.user_id == SessionRecord.user_id)
            .where(
                SessionRecord.finished_at.is_not(None),
                Consent.allow_stats.is_(True),
            )
        )
        .scalars()
        .all()
    )


SMALL_CELL = 3  # 单个选项少于该人数时隐藏（互补抑制）

UNDECIDED_OPTION = {"id": "undecided", "label": "暂不判断", "kind": "defer"}


def _cell_ids(topic: Topic) -> list[dict]:
    """统计格子：始终保持全部选项（含后端追加的“暂不判断”）。"""
    cells: list[dict] = []
    for o in topic.options or []:
        key = o.get("key") or o.get("id")
        if not key:
            continue
        cells.append({"id": key, "label": o.get("label", key)})
    if not any(c["id"] == "undecided" for c in cells):
        cells.append({"id": "undecided", "label": "暂不判断"})
    return cells


def _build_group(counts: dict[str, int], n: int, cells: list[dict]) -> dict:
    """按互补抑制规则构造一组 cell；无法抑制时整组隐藏。"""
    if n < config.STAT_MIN_SAMPLE:
        return {
            "suppressed": True,
            "reason": "SAMPLE_TOO_SMALL",
            "cells": [{"id": c["id"], "label": c["label"], "percent": None, "suppressed": True} for c in cells],
        }
    hidden = {c["id"] for c in cells if 0 < counts.get(c["id"], 0) < SMALL_CELL}
    if len(hidden) == 1:
        # 只藏一格时再藏最小的一格，使被隐藏人数合计至少 SMALL_CELL（防止总数相减反推）
        hidden_total = sum(counts.get(cid, 0) for cid in hidden)
        while hidden_total < SMALL_CELL:
            candidates = [c for c in cells if c["id"] not in hidden and counts.get(c["id"], 0) > 0]
            if not candidates:
                break
            pick = min(candidates, key=lambda c: counts.get(c["id"], 0))
            hidden.add(pick["id"])
            hidden_total += counts.get(pick["id"], 0)
        if hidden_total < SMALL_CELL:
            return {
                "suppressed": True,
                "reason": "SMALL_CELL_PROTECTION",
                "cells": [
                    {"id": c["id"], "label": c["label"], "percent": None, "suppressed": True} for c in cells
                ],
            }
    if hidden and all(c["id"] in hidden for c in cells):
        # 全部格子都被隐藏时，整组不展示（否则会剩下一组空白格）
        return {
            "suppressed": True,
            "reason": "SMALL_CELL_PROTECTION",
            "cells": [
                {"id": c["id"], "label": c["label"], "percent": None, "suppressed": True} for c in cells
            ],
        }
    out = []
    for c in cells:
        cnt = counts.get(c["id"], 0)
        if c["id"] in hidden:
            out.append({"id": c["id"], "label": c["label"], "percent": None, "suppressed": True})
        else:
            out.append(
                {"id": c["id"], "label": c["label"], "percent": round(cnt / n * 100), "suppressed": False}
            )
    return {"suppressed": False, "reason": None, "cells": out}


def _after_key(s: SessionRecord) -> str:
    """辩论后立场（lsw）：topic_distribution 预置 _stance_after（最后一次辩论后的立场，未辩论沿用初始立场）。"""
    return getattr(s, "_stance_after", "") or s.initial_stance or "undecided"


def _distribution_rows(sessions: list[SessionRecord], topic: Topic) -> dict:
    n = len(sessions)
    if n < config.STAT_MIN_SAMPLE:
        return {
            "n": None,
            "n_bucket": "<10",
            "suppressed": True,
            "reason": "SAMPLE_TOO_SMALL",
            "threshold_met": False,
            "groups": None,
            "switched": None,
            "no_judgment": None,
            "minority_count": None,
            "certainty": {},
        }

    cells = _cell_ids(topic)
    initial: dict[str, int] = {}
    final: dict[str, int] = {}
    after: dict[str, int] = {}
    changed: dict[str, int] = {"changed": 0, "unchanged": 0}
    for s in sessions:
        if s.initial_stance:
            initial[s.initial_stance] = initial.get(s.initial_stance, 0) + 1
        # 最终立场：会话重新判断的立场；为空记为“暂不判断”
        fk = s.final_stance or "undecided"
        final[fk] = final.get(fk, 0) + 1
        ak = _after_key(s)
        after[ak] = after.get(ak, 0) + 1
        changed["changed" if s.changed else "unchanged"] += 1

    certainty = {"more_certain": 0, "no_change": 0, "understand_other": 0}
    for s in sessions:
        if s.certainty_shift in certainty:
            certainty[s.certainty_shift] += 1

    judged_final = [s for s in sessions if s.final_stance]
    minority_count = 0
    if judged_final:
        counts = [final.get(s.final_stance, 0) for s in judged_final]
        min_count = min(counts)
        minority_count = sum(1 for c in counts if c == min_count)

    groups = {
        "initial": _build_group(initial, n, cells),
        "final": _build_group(final, n, cells),
        "after_debate": _build_group(after, n, cells),
        "changed": _build_group(
            changed, n, [{"id": "changed", "label": "改变了"}, {"id": "unchanged", "label": "未改变"}]
        ),
    }
    # 只要有格子被隐藏，顶层的精确数（改变人数 / 暂不判断人数 / 少数人数 / 笃定度）
    # 就可能被用来相减反推，必须一并隐藏。前端只负责不显示，抑制必须在服务端完成。
    raw = {
        "switched": sum(1 for s in sessions if s.changed),
        "no_judgment": sum(1 for s in sessions if not s.final_stance),
        "minority_count": minority_count,
        "certainty": certainty,
    }
    hidden_cells = any(
        cell.get("suppressed") for group in groups.values() for cell in (group.get("cells") or [])
    )
    if hidden_cells:
        raw = {"switched": None, "no_judgment": None, "minority_count": None, "certainty": {}}
    return {
        "n": n,
        "n_bucket": None,
        "suppressed": False,
        "reason": None,
        "threshold_met": True,
        "groups": groups,
        **raw,
    }


def _stance_after_map(db: DBSession, topic_id: str, user_ids: list[int]) -> dict[int, str]:
    """{user_id: 该议题下最后一次辩论后的立场}；没辩过或未记录则为空。"""
    if not user_ids:
        return {}
    rows = (
        db.query(DebateParticipant, Debate.created_at)
        .join(Debate, Debate.id == DebateParticipant.debate_id)
        .filter(
            Debate.topic_id == topic_id,
            DebateParticipant.user_id.in_(user_ids),
            DebateParticipant.kind == "user",
            DebateParticipant.stance_after != "",
        )
        .order_by(Debate.created_at.asc())
        .all()
    )
    out: dict[int, str] = {}
    for p, _c in rows:
        out[p.user_id] = p.stance_after  # 升序遍历，最后留下的即最新一次
    return out


def topic_distribution(db: DBSession, topic_id: str, group_by: str | None = None) -> dict:
    topic = db.get(Topic, topic_id)
    if topic is None:
        return {
            "topic_id": topic_id,
            "min_sample": config.STAT_MIN_SAMPLE,
            "overall": {
                "n": None,
                "n_bucket": "<10",
                "suppressed": True,
                "reason": "SAMPLE_TOO_SMALL",
                "threshold_met": False,
                "groups": None,
                "switched": None,
                "no_judgment": None,
                "minority_count": None,
                "certainty": {},
            },
        }
    sessions = (
        db.query(SessionRecord)
        .filter(
            SessionRecord.topic_id == topic_id,
            SessionRecord.finished_at.is_not(None),
            SessionRecord.id.in_(consented_session_ids(db)),
        )
        .all()
    )
    # 辩论后立场：参与过辩论者用最后一次辩论后的立场；未参与辩论者沿用初始立场
    after = _stance_after_map(db, topic_id, sorted({s.user_id for s in sessions if s.user_id}))
    for s in sessions:
        s._stance_after = after.get(s.user_id, "") or s.initial_stance
    result = {"topic_id": topic_id, "min_sample": config.STAT_MIN_SAMPLE, "overall": _distribution_rows(sessions, topic)}
    if group_by in ("age_group", "gender"):
        col = User.age_group if group_by == "age_group" else User.gender
        users = {u.id: u for u in db.query(User).filter(col != "").all()}
        groups: dict[str, list[SessionRecord]] = {}
        for s in sessions:
            u = users.get(s.user_id)
            if u is not None:
                groups.setdefault(getattr(u, group_by), []).append(s)
        result["groups"] = [
            {"group": g, **_distribution_rows(rows, topic)} for g, rows in sorted(groups.items())
        ]
    return result


def related_topics(db: DBSession, topic: Topic) -> list[dict]:
    ids = topic.related_topic_ids or []
    if not ids:
        return []
    rows = db.query(Topic).filter(Topic.id.in_(ids), Topic.status == "published").all()
    return [{"id": t.id, "title": t.title, "summary": t.summary, "domain": t.domain} for t in rows]


def topic_opinions(db: DBSession, topic_id: str, limit: int = 10) -> list[dict]:
    rows = (
        db.query(Opinion)
        .filter(Opinion.topic_id == topic_id, Opinion.status == "visible")
        .order_by(Opinion.likes.desc(), Opinion.created_at.desc())
        .limit(limit)
        .all()
    )
    users = {u.id: u for u in db.query(User).filter(User.id.in_([o.user_id for o in rows] or [0])).all()}
    return [
        {
            "id": o.id,
            "content": o.content,
            "likes": o.likes,
            "author_nickname": (users.get(o.user_id).nickname if users.get(o.user_id) else ""),
            "created_at": o.created_at.isoformat(),
        }
        for o in rows
    ]


def my_opinions(db: DBSession, user_id: int) -> list[dict]:
    rows = (
        db.query(Opinion)
        .filter(Opinion.user_id == user_id)
        .order_by(Opinion.created_at.desc())
        .all()
    )
    topic_titles = {
        t.id: t.title for t in db.query(Topic).filter(Topic.id.in_([o.topic_id for o in rows] or ["-"])).all()
    }
    return [
        {
            "id": o.id,
            "topic_id": o.topic_id,
            "topic_title": topic_titles.get(o.topic_id, o.topic_id),
            "content": o.content,
            "likes": o.likes,
            "status": o.status,
            "created_at": o.created_at.isoformat(),
        }
        for o in rows
    ]


def weekly_report(db: DBSession, user_id: int) -> dict:
    now = utcnow()
    since = now - timedelta(days=7)
    sessions = (
        db.query(SessionRecord)
        .filter(
            SessionRecord.user_id == user_id,
            SessionRecord.finished_at.is_not(None),
            SessionRecord.finished_at >= since,
        )
        .all()
    )
    debate_ids = [
        p.debate_id
        for p in db.query(DebateParticipant)
        .filter(DebateParticipant.user_id == user_id, DebateParticipant.kind == "user")
        .all()
    ]
    debates_finished = 0
    if debate_ids:
        debates_finished = (
            db.query(Debate).filter(Debate.id.in_(debate_ids), Debate.status == "finished").count()
        )

    judged = [s for s in sessions if s.final_stance]
    minority_times = 0
    for s in judged:
        same = (
            db.query(SessionRecord)
            .filter(
                SessionRecord.topic_id == s.topic_id,
                SessionRecord.finished_at.is_not(None),
                SessionRecord.user_id == user_id,
            )
            .all()
        )
        counts: dict[str, int] = {}
        for row in same:
            if row.final_stance:
                counts[row.final_stance] = counts.get(row.final_stance, 0) + 1
        if counts:
            min_count = min(counts.values())
            if counts.get(s.final_stance, 0) == min_count and min_count < max(counts.values()):
                minority_times += 1

    topics_seen = sorted({s.topic_id for s in sessions})
    days_active = len({s.finished_at.date().isoformat() for s in sessions})
    unchanged = [s for s in judged if not s.changed]
    return {
        "participated": len(sessions),
        "switched": sum(1 for s in sessions if s.changed),
        "minority_times": minority_times,
        "debates_finished": debates_finished,
        "topics_seen": topics_seen,
        "days_active": days_active,
        "window_days": 7,
        "certainty_more": sum(1 for s in unchanged if s.certainty_shift == "more_certain"),
        "certainty_understand": sum(1 for s in unchanged if s.certainty_shift == "understand_other"),
    }


def detail_stats(db: DBSession, user_id: int, period: str = "all") -> dict:
    """详细统计：周 / 月 / 全部。比例以 x/y 形式返回，由前端直接呈现。"""
    now = utcnow()
    if period == "week":
        since = now - timedelta(days=7)
    elif period == "month":
        since = now - timedelta(days=30)
    else:
        since = None

    since_naive = since.replace(tzinfo=None) if since else None

    def in_window(dt):
        if since is None:
            return True
        if dt is None:
            return False
        # SQLite 读回 naive 时间（按 UTC 存），统一与 naive 比较即可
        return dt.replace(tzinfo=None) >= since_naive

    sessions = [s for s in db.query(SessionRecord).filter(SessionRecord.user_id == user_id).all() if s.finished_at and in_window(s.finished_at)]
    my_parts = db.query(DebateParticipant).filter(DebateParticipant.user_id == user_id, DebateParticipant.kind == "user").all()
    debate_ids = [p.debate_id for p in my_parts]
    debates = [d for d in db.query(Debate).filter(Debate.id.in_(debate_ids or ["-"])).all() if d.status == "finished" and in_window(d.finished_at or d.created_at)]
    opinions = [o for o in db.query(Opinion).filter(Opinion.user_id == user_id, Opinion.status == "visible").all() if in_window(o.created_at)]

    # 成为少数派：该议题下所有已完成的判断中，我的最终立场是人数最少的一方（且有对立）
    minority = 0
    # 他人的判断只计入同意统计（allow_stats）的会话，与群体统计口径一致
    consented = set(consented_session_ids(db))
    for s in sessions:
        if not s.final_stance:
            continue
        rows = [
            r
            for r in db.query(SessionRecord).filter(SessionRecord.topic_id == s.topic_id, SessionRecord.finished_at.is_not(None)).all()
            if r.user_id == user_id or r.id in consented
        ]
        counts: dict[str, int] = {}
        for r in rows:
            if r.final_stance:
                counts[r.final_stance] = counts.get(r.final_stance, 0) + 1
        if counts and counts.get(s.final_stance, 0) == min(counts.values()) and min(counts.values()) < max(counts.values()):
            minority += 1

    # 辩友改变立场：人人辩论中对手的 stance_after 与其 stance 不同；分母 = 人人辩论数
    human_debates = [d for d in debates if d.mode == "human"]
    opp_switched = 0
    for d in human_debates:
        mine = next((p for p in my_parts if p.debate_id == d.id), None)
        if mine is None:
            continue
        opp = db.query(DebateParticipant).filter(DebateParticipant.debate_id == d.id, DebateParticipant.side != mine.side).first()
        if opp is not None and opp.stance_after and opp.stance_after != opp.stance:
            opp_switched += 1

    return {
        "period": period,
        "topics_joined": len({s.topic_id for s in sessions}),
        "sessions_finished": len(sessions),
        "debates_finished": len(debates),
        "opinions_posted": len(opinions),
        "minority": minority,
        "minority_denominator": len([s for s in sessions if s.final_stance]),
        "switched": sum(1 for s in sessions if s.changed),
        "switched_denominator": len(sessions),
        "opponent_switched": opp_switched,
        "opponent_switched_denominator": len(human_debates),
    }


def personal_profile(db: DBSession, user_id: int) -> dict:
    """人物画像：基于本人被保留的判断与辩论记录。"""
    sessions = (
        db.query(SessionRecord)
        .filter(SessionRecord.user_id == user_id, SessionRecord.finished_at.is_not(None))
        .all()
    )
    parts = (
        db.query(DebateParticipant)
        .filter(DebateParticipant.user_id == user_id, DebateParticipant.kind == "user")
        .all()
    )
    debate_ids = [p.debate_id for p in parts]
    debates_finished = 0
    debate_switched = 0
    if debate_ids:
        finished = (
            db.query(Debate)
            .filter(Debate.id.in_(debate_ids), Debate.status == "finished")
            .all()
        )
        debates_finished = len(finished)
        by_debate = {p.debate_id: p for p in parts}
        debate_switched = sum(
            1
            for d in finished
            if by_debate.get(d.id) and by_debate[d.id].stance_after and by_debate[d.id].stance_after != by_debate[d.id].stance
        )

    judged = [s for s in sessions if s.final_stance]
    n = len(judged)
    switched = sum(1 for s in judged if s.changed)
    minority_times = 0
    final_counts: dict[str, int] = {}
    for s in judged:
        final_counts[s.final_stance] = final_counts.get(s.final_stance, 0) + 1
    if n:
        min_count = min(final_counts.values())
        minority_times = sum(1 for s in judged if final_counts.get(s.final_stance, 0) == min_count and min_count < max(final_counts.values()))
    unchanged = [s for s in judged if not s.changed]
    certainty_recorded = [s for s in unchanged if s.certainty_shift]
    certainty_rate = (
        sum(1 for s in certainty_recorded if s.certainty_shift == "more_certain") / len(certainty_recorded)
        if certainty_recorded
        else None
    )

    domain_ids = sorted({s.topic_id for s in sessions})
    domain_counts: dict[str, int] = {}
    if domain_ids:
        for t in db.query(Topic).filter(Topic.id.in_(domain_ids)).all():
            domain_counts[t.domain] = domain_counts.get(t.domain, 0) + 1
    days_active = len({s.finished_at.date().isoformat() for s in sessions})
    support_share = final_counts.get("support", 0) / n if n else None

    switch_rate = switched / n if n else None
    minority_rate = minority_times / n if n else None
    title = _profile_title(n, debates_finished, switch_rate, minority_rate, certainty_rate, days_active)

    return {
        "participated": len(sessions),
        "switched": switched,
        "switch_rate": round(switch_rate, 2) if switch_rate is not None else None,
        "minority_times": minority_times,
        "minority_rate": round(minority_rate, 2) if minority_rate is not None else None,
        "certainty_rate": round(certainty_rate, 2) if certainty_rate is not None else None,
        "certainty_recorded": len(certainty_recorded),
        "debates_finished": debates_finished,
        "debate_switched": debate_switched,
        "days_active": days_active,
        "domain_counts": domain_counts,
        "final_stances": final_counts,
        "support_share": round(support_share, 2) if support_share is not None else None,
        "title": title,
    }


def _profile_title(
    n_judged: int,
    debates: int,
    switch_rate: float | None,
    minority_rate: float | None,
    certainty_rate: float | None,
    days_active: int,
) -> str:
    if n_judged == 0 and debates == 0:
        return "暂无判断记录"
    if switch_rate is not None and switch_rate >= 0.5:
        return "较多修正立场"
    if minority_rate is not None and minority_rate >= 0.5:
        return "常持少数立场"
    if certainty_rate is not None and certainty_rate >= 0.6:
        return "立场更趋笃定"
    if switch_rate == 0 and n_judged >= 2:
        return "立场稳定"
    if days_active >= 3:
        return "活跃用户"
    return "参与度一般"


def my_sessions_history(db: DBSession, user_id: int) -> list[dict]:
    sessions = (
        db.query(SessionRecord)
        .filter(SessionRecord.user_id == user_id)
        .order_by(SessionRecord.created_at.desc())
        .all()
    )
    topics = {
        t.id: t
        for t in db.query(Topic).filter(Topic.id.in_([s.topic_id for s in sessions] or ["-"])).all()
    }
    # 立场轨迹：该用户在该议题下所有辩论（按时间升序）的 (辩论前立场, 辩论后立场)
    my_parts = db.query(DebateParticipant).filter(
        DebateParticipant.user_id == user_id, DebateParticipant.kind == "user"
    ).all()
    debate_rows = {d.id: d for d in db.query(Debate).filter(Debate.id.in_([p.debate_id for p in my_parts] or ["-"])).all()} if my_parts else {}
    trails: dict[str, list[dict]] = {}
    for p in my_parts:
        d = debate_rows.get(p.debate_id)
        if d is None:
            continue
        trails.setdefault(d.topic_id, []).append({
            "stance": p.stance,
            "stance_after": p.stance_after,
            "debate_id": d.id,
            "at": d.created_at.isoformat(),
        })
    for v in trails.values():
        v.sort(key=lambda x: x["at"])
    return [
        {
            "id": s.id,
            "topic_id": s.topic_id,
            "topic_title": topics[s.topic_id].title if s.topic_id in topics else s.topic_id,
            "trail": _stance_trail(s, trails.get(s.topic_id, [])),
            "initial_stance_label": (
                stance_label(topics[s.topic_id], s.initial_stance) if s.topic_id in topics else s.initial_stance
            ),
            "final_stance_label": (
                stance_label(topics[s.topic_id], s.final_stance) if s.topic_id in topics else s.final_stance
            ),
            "domain": topics[s.topic_id].domain if s.topic_id in topics else "",
            "initial_stance": s.initial_stance,
            "final_stance": s.final_stance,
            "changed": s.changed,
            "certainty_shift": s.certainty_shift,
            "certainty_label": CERTAINTY_LABELS.get(s.certainty_shift, ""),
            "rounds_used": s.rounds_used,
            "max_rounds": s.max_rounds,
            "state": s.state,
            "finished": s.finished_at is not None,
            "created_at": s.created_at.isoformat(),
        }
        for s in sessions
    ]


def _stance_trail(session: SessionRecord, debates: list[dict]) -> list[str]:
    """立场轨迹：判断初始立场 →（判断会话内重新判断后的立场，若不同）→ 每次辩论后立场。
    相邻重复合并；返回立场 key 列表。"""
    seq: list[str] = []
    for k in [session.initial_stance, session.final_stance] + [d.get("stance_after") or "" for d in debates]:
        if k and (not seq or seq[-1] != k):
            seq.append(k)
    return seq


def my_debates_history(db: DBSession, user_id: int, include_messages: bool = True) -> list[dict]:
    parts = (
        db.query(DebateParticipant)
        .filter(DebateParticipant.user_id == user_id, DebateParticipant.kind == "user")
        .all()
    )
    if not parts:
        return []
    debates = (
        db.query(Debate)
        .filter(Debate.id.in_([p.debate_id for p in parts]))
        .order_by(Debate.created_at.desc())
        .all()
    )
    topics = {
        t.id: t for t in db.query(Topic).filter(Topic.id.in_([d.topic_id for d in debates] or ["-"])).all()
    }
    by_id = {p.debate_id: p for p in parts}
    items = []
    for d in debates:
        p = by_id[d.id]
        opponent = (
            db.query(DebateParticipant)
            .filter(DebateParticipant.debate_id == d.id, DebateParticipant.side != p.side)
            .first()
        )
        msgs = []
        if include_messages:
            rows = (
                db.query(DebateMessage)
                .filter(DebateMessage.debate_id == d.id)
                .order_by(DebateMessage.id.asc())
                .all()
            )
            msgs = [
                {
                    "side": m.side,
                    "kind": m.kind,
                    "content": m.content,
                    "round_no": m.round_no,
                    "created_at": m.created_at.isoformat(),
                }
                for m in rows
            ]
        items.append(
            {
                "id": d.id,
                "topic_id": d.topic_id,
                "topic_title": topics[d.topic_id].title if d.topic_id in topics else d.topic_id,
                "domain": topics[d.topic_id].domain if d.topic_id in topics else "",
                "mode": d.mode,
                "status": d.status,
                "end_reason": d.end_reason,
                "my_side": p.side,
                "stance": p.stance,
                "stance_after": p.stance_after,
                "certainty_after": p.certainty_after,
                "certainty_label": CERTAINTY_LABELS.get(p.certainty_after, ""),
                "opponent_nickname": opponent.nickname if opponent else "",
                "opponent_kind": opponent.kind if opponent else "",
                "opponent_stance": opponent.stance if opponent else "",
                "messages_purged": bool(d.messages_purged),
                "rounds": {
                    "mine": db.query(DebateMessage)
                    .filter(DebateMessage.debate_id == d.id, DebateMessage.side == p.side, DebateMessage.kind == "user")
                    .count(),
                },
                "messages": msgs,
                "created_at": d.created_at.isoformat(),
            }
        )
    return items


def purge_user_data(db: DBSession, user_id: int) -> dict:
    """删除某用户的全部个人记录。"""
    sessions = db.query(SessionRecord).filter(SessionRecord.user_id == user_id).all()
    session_ids = [s.id for s in sessions]
    msg_deleted = 0
    if session_ids:
        msg_deleted = (
            db.query(Message)
            .filter(Message.session_id.in_(session_ids))
            .delete(synchronize_session=False)
        )
        db.query(SessionRecord).filter(SessionRecord.user_id == user_id).delete(
            synchronize_session=False
        )
    parts = (
        db.query(DebateParticipant)
        .filter(DebateParticipant.user_id == user_id, DebateParticipant.kind == "user")
        .all()
    )
    debate_ids = [p.debate_id for p in parts]
    dm_deleted = 0
    debates_deleted = 0
    if debate_ids:
        dm_deleted = (
            db.query(DebateMessage)
            .filter(DebateMessage.debate_id.in_(debate_ids))
            .delete(synchronize_session=False)
        )
        db.query(DebateParticipant).filter(DebateParticipant.debate_id.in_(debate_ids)).delete(
            synchronize_session=False
        )
        debates_deleted = (
            db.query(Debate).filter(Debate.id.in_(debate_ids)).delete(synchronize_session=False)
        )
    lobby_deleted = (
        db.query(LobbyEntry).filter(LobbyEntry.user_id == user_id).delete(synchronize_session=False)
    )
    opinions_deleted = (
        db.query(Opinion).filter(Opinion.user_id == user_id).delete(synchronize_session=False)
    )
    notifications_deleted = (
        db.query(Notification)
        .filter(Notification.user_id == user_id)
        .delete(synchronize_session=False)
    )
    db.commit()
    return {
        "sessions": len(session_ids),
        "messages": msg_deleted,
        "debates": debates_deleted,
        "debate_messages": dm_deleted,
        "lobby": lobby_deleted,
        "opinions": opinions_deleted,
        "notifications": notifications_deleted,
    }


def count_waiting_lobby(db: DBSession, topic_id: str) -> int:
    return (
        db.query(func.count(LobbyEntry.id))
        .filter(LobbyEntry.topic_id == topic_id, LobbyEntry.status == "waiting")
        .scalar()
        or 0
    )
