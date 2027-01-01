import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api import auth, digests, health, items, lingowhale, rag, runs, sources, tasks, webhooks
from app.core.config import settings
from app.core.database import close_db, init_db
from app.core.rate_limiter import RateLimitMiddleware
from app.core.redis_client import redis_client
from app.core.scheduler import scheduler
from app.core.task_manager import task_manager
from app.services.rag_service import rag_service
from app.services.telegram_polling import TelegramPolling

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifecycle management (PostgreSQL + pgvector + Redis + Scheduler + Telegram)."""
    logger.info("启动 WenDao v2.0 服务...")

    # 1. Initialize PostgreSQL + pgvector + pg_trgm
    await init_db()
    logger.info("PostgreSQL + pgvector 初始化完成")

    # 2. Connect Redis
    await redis_client.connect()
    logger.info("Redis连接成功")

    # 3. Start APScheduler
    scheduler.start()
    logger.info("任务调度器已启动")

    # 4. Background backfill for any unindexed Item embeddings
    rag_task = asyncio.create_task(rag_service.backfill_missing_embeddings(limit=50))

    # 5. Start Telegram long-polling service
    telegram_polling = TelegramPolling()
    await telegram_polling.start()
    logger.info("Telegram 轮询服务已启动")

    yield

    logger.info("正在关闭 WenDao v2.0 服务...")
    if not rag_task.done():
        rag_task.cancel()
        try:
            await rag_task
        except asyncio.CancelledError:
            pass
    await telegram_polling.stop()
    logger.info("Telegram 轮询服务已停止")
    await task_manager.shutdown()
    scheduler.shutdown()
    await redis_client.disconnect()
    await close_db()
    logger.info("服务已关闭")


app = FastAPI(
    title="WenDao (AI自动化订阅助手)",
    description="基于 FastAPI、PostgreSQL (pgvector + pg_trgm)、Redis 与 AI 分层模型的自动化订阅与信息流系统",
    version=settings.VERSION,
    lifespan=lifespan,
)


@app.exception_handler(HTTPException)
async def unified_http_exception_handler(request: Request, exc: HTTPException):
    """Normalize HTTPException into API_V2_SPEC 1.3 error structure {code, detail, fields}."""
    if isinstance(exc.detail, dict) and "code" in exc.detail and "detail" in exc.detail:
        payload = {
            "code": exc.detail["code"],
            "detail": exc.detail["detail"],
            "fields": exc.detail.get("fields") or {},
        }
    else:
        payload = {
            "code": f"HTTP_{exc.status_code}",
            "detail": str(exc.detail),
            "fields": {},
        }
    return JSONResponse(status_code=exc.status_code, content=payload, headers=exc.headers)


app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.add_middleware(RateLimitMiddleware, max_requests=60, window_seconds=60)

# WenDao v2.0 Core Routes (legacy /api/v1/subscriptions and /api/v1/history removed)
app.include_router(auth.router, prefix="/api/v1/auth", tags=["认证"])
app.include_router(tasks.router, prefix="/api/v1/tasks", tags=["异步任务"])
app.include_router(sources.router, prefix="/api/v1/sources", tags=["信息源管理"])
app.include_router(items.router, prefix="/api/v1/items", tags=["信息流内容"])
app.include_router(digests.router, prefix="/api/v1/digests", tags=["分类推送与历史"])
app.include_router(rag.router, prefix="/api/v1/rag", tags=["知识检索 RAG"])

# Retained Operations & Integrations Routes
app.include_router(health.router, prefix="/api/v1/health", tags=["健康检查"])
app.include_router(lingowhale.router, prefix="/api/v1/lingowhale", tags=["语鲸"])
app.include_router(runs.router, prefix="/api/v1/runs", tags=["运行快照"])
app.include_router(webhooks.router, prefix="/api/v1/webhooks", tags=["Webhook"])

# Built Frontend SPA Hosting (web/dist)
WEB_DIST_DIR = Path(__file__).resolve().parent.parent / "web" / "dist"
WEB_INDEX_FILE = WEB_DIST_DIR / "index.html"

if (WEB_DIST_DIR / "assets").is_dir():
    app.mount(
        "/assets",
        StaticFiles(directory=str(WEB_DIST_DIR / "assets")),
        name="web-assets",
    )


@app.get("/")
async def root():
    if WEB_INDEX_FILE.is_file():
        return FileResponse(str(WEB_INDEX_FILE))
    return {
        "service": "WenDao (AI自动化订阅助手)",
        "version": settings.VERSION,
        "docs": "/docs",
        "redoc": "/redoc",
    }


@app.get("/{full_path:path}", include_in_schema=False)
async def serve_spa_fallback(full_path: str):
    """Serve static assets from web/dist or fall back to index.html for SPA routes."""
    if not WEB_INDEX_FILE.is_file():
        raise HTTPException(status_code=404, detail="Not Found")

    # Never swallow API or OpenAPI paths
    if full_path == "api" or full_path.startswith("api/") or full_path in ("docs", "redoc", "openapi.json"):
        raise HTTPException(status_code=404, detail="Not Found")

    dist_root = WEB_DIST_DIR.resolve()
    candidate = (dist_root / full_path).resolve()
    try:
        candidate.relative_to(dist_root)
    except ValueError:
        raise HTTPException(status_code=404, detail="Not Found")

    if candidate.is_file():
        return FileResponse(str(candidate))
    return FileResponse(str(WEB_INDEX_FILE))


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "app.main:app",
        host=settings.HOST,
        port=settings.PORT,
        reload=settings.DEBUG,
    )
