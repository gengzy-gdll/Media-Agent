"""Media-Agent 后端应用入口。

启动：cd backend && python3 -m uvicorn app.main:app --port 8000
- /api/* 为接口；前端静态文件由本服务托管（仓库根 frontend/）。
"""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from . import config
from . import aggregates
from .database import Base, SessionLocal, engine, ensure_schema
from .routers import admin, auth, debates, me, sessions, statistics, stats, topics
from .seed import seed_all


@asynccontextmanager
async def lifespan(_app: FastAPI):
    Base.metadata.create_all(bind=engine)
    ensure_schema()  # 旧库补齐新增列（claims / challenge_groups / lsw 新列）
    with SessionLocal() as _db:
        aggregates.migrate_age_groups(_db)
    db = SessionLocal()
    try:
        from .auth import prune_expired_tokens

        prune_expired_tokens(db)
        db.commit()
        seed_all(db)
    finally:
        db.close()
    yield


app = FastAPI(
    title="回声",
    description="议题判断与辩论平台。",
    version="2.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth.router)
app.include_router(topics.router)
app.include_router(sessions.router)
app.include_router(debates.router)
app.include_router(me.router)
app.include_router(stats.router)
app.include_router(statistics.router)
app.include_router(admin.router)


@app.get("/api/health")
def health():
    return {
        "status": "ok",
        "llm_enabled": config.LLM_ENABLED,
        "model": config.MODEL_NAME if config.LLM_ENABLED else "(降级模式：预设脚本)",
        "api_version": "2.0.0",
    }


# 兼容旧别名：/api/statistics/{topic_id} 仍可用
# （statistics.router 提供，见 routers/statistics.py）

# 前端静态托管（免构建 SPA）；必须挂在 API 路由之后。
if config.FRONTEND_DIR.exists():
    app.mount("/", StaticFiles(directory=str(config.FRONTEND_DIR), html=True), name="frontend")
else:
    @app.get("/")
    def root():
        return {"message": "frontend/ 目录不存在，请查看 frontend/README.md"}
