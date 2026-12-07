"""旧路径兼容：/api/statistics/{topic_id} 返回总体分布（不再需要登录）。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session as DBSession

from .. import aggregates, config
from ..database import get_db
from ..models import Topic

router = APIRouter(prefix="/api/statistics", tags=["statistics"])


@router.get("/{topic_id}")
def topic_statistics(topic_id: str, db: DBSession = Depends(get_db)):
    topic = db.get(Topic, topic_id)
    if topic is None:
        raise HTTPException(status_code=404, detail="议题不存在")
    dist = aggregates.topic_distribution(db, topic_id)
    overall = dist["overall"]
    return {
        "topic_id": topic_id,
        "options": topic.options,
        "hint": (
            None
            if overall["threshold_met"]
            else f"样本少于 {config.STAT_MIN_SAMPLE} 人，暂不展示人数与百分比，避免反推个体"
        ),
        **overall,
    }
