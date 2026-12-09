"""议题种子加载：content/topics/*/topic.json -> 数据库。

- 首次启动自动入库；
- 文件 version 高于库内版本时更新内容字段（status/reviewer 保留库内人工结果，除非文件标注 force_status）；
- 重复运行是幂等的。

CLI：python -m app.seed [--reset]
"""

from __future__ import annotations

import argparse

from sqlalchemy.orm import Session as DBSession

from . import config, topic_loader
from .database import Base, SessionLocal, engine, ensure_schema
from .models import ReviewLog, Source, Topic


def seed_all(db: DBSession, force: bool = False) -> dict:
    topics = topic_loader.load_topic_files(config.CONTENT_DIR)
    created, updated, skipped = 0, 0, 0
    for data in topics:
        existing = db.get(Topic, data["id"])
        if existing is None or force:
            if existing is None:
                topic = Topic(
                    id=data["id"],
                    title=data["title"],
                    domain=data["domain"],
                    summary=data["summary"],
                    epigraph=data.get("epigraph", ""),
                    context=data["context"],
                    question=data.get("question", ""),
                    claims=data["claims"],
                    challenge_groups=data["challenge_groups"],
                    judgment_prompt=data["judgment_prompt"],
                    stakeholders=data["stakeholders"],
                    options=data["options"],
                    stance_opposites=data["stance_opposites"],
                    consideration_dimensions=data["consideration_dimensions"],
                    feedback_note=data["feedback_note"],
                    related_reading=data["related_reading"],
                    related_topic_ids=data["related_topic_ids"],
                    status=data["status"],
                    version=data["version"],
                    reviewer=data["reviewer"],
                    review_note=data["review_note"],
                )
                db.add(topic)
                db.flush()
                for s in data["sources"]:
                    db.add(
                        Source(
                            id=f"{data['id']}::{s['id']}",
                            topic_id=data["id"],
                            title=s["title"],
                            url=s["url"],
                            source_type=s["source_type"],
                            publisher=s["publisher"],
                            published_at=s["published_at"],
                            language=s["language"],
                            checked_at=s["checked_at"],
                            note=s["note"],
                        )
                    )
                created += 1
            continue
        if data["version"] > existing.version:
            existing.title = data["title"]
            existing.domain = data["domain"]
            existing.summary = data["summary"]
            existing.epigraph = data.get("epigraph", "")
            existing.context = data["context"]
            existing.question = data.get("question", "")
            existing.claims = data["claims"]
            existing.challenge_groups = data["challenge_groups"]
            existing.judgment_prompt = data["judgment_prompt"]
            existing.stakeholders = data["stakeholders"]
            existing.options = data["options"]
            existing.stance_opposites = data["stance_opposites"]
            existing.consideration_dimensions = data["consideration_dimensions"]
            existing.feedback_note = data["feedback_note"]
            existing.related_reading = data["related_reading"]
            existing.related_topic_ids = data["related_topic_ids"]
            existing.version = data["version"]
            db.query(Source).filter(Source.topic_id == data["id"]).delete(synchronize_session=False)
            for s in data["sources"]:
                db.add(
                    Source(
                        id=f"{data['id']}::{s['id']}",
                        topic_id=data["id"],
                        title=s["title"],
                        url=s["url"],
                        source_type=s["source_type"],
                        publisher=s["publisher"],
                        published_at=s["published_at"],
                        language=s["language"],
                        checked_at=s["checked_at"],
                        note=s["note"],
                    )
                )
            updated += 1
        else:
            skipped += 1
    db.commit()
    return {"created": created, "updated": updated, "skipped": skipped}


def reset_and_seed() -> dict:
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        db.add(ReviewLog(topic_id="system", action="create", reviewer="seed", note="重建并导入议题库"))
        result = seed_all(db, force=True)
        db.commit()
        return result
    finally:
        db.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Media-Agent 议题种子工具")
    parser.add_argument("--reset", action="store_true", help="清空全部数据表并重新导入议题")
    args = parser.parse_args()
    if args.reset:
        result = reset_and_seed()
    else:
        Base.metadata.create_all(bind=engine)
        ensure_schema()
        db = SessionLocal()
        try:
            result = seed_all(db)
        finally:
            db.close()
    print(f"seed done: {result}")
