import asyncio
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
import logging
from contextlib import asynccontextmanager

from app.api import subscriptions, webhooks, health, history, rag, lingowhale, runs
from app.core.config import settings
from app.core.redis_client import redis_client
from app.core.scheduler import scheduler
from app.core.rate_limiter import RateLimitMiddleware
from app.services.rag_service import rag_service
from app.services.telegram_polling import TelegramPolling

# 配置日志
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)

@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    应用生命周期管理
    """
    # 启动时
    logger.info("启动AI自动化订阅助手服务...")
    
    # 连接Redis
    await redis_client.connect()
    logger.info("Redis连接成功")

    # 恢复上次中断遗留在 processing 队列中的订阅任务
    await redis_client.recover_inflight_subscriptions()

    # 启动调度器
    scheduler.start()
    logger.info("任务调度器已启动")

    # 异步后台恢复/重建 RAG 索引，避免阻塞 FastAPI 启动
    rag_task = asyncio.create_task(rag_service.rebuild_from_redis())

    # 启动 Telegram 轮询服务
    telegram_polling = TelegramPolling()
    await telegram_polling.start()
    logger.info("Telegram 轮询服务已启动")

    yield

    # 关闭时
    logger.info("正在关闭服务...")
    if not rag_task.done():
        rag_task.cancel()
        try:
            await rag_task
        except asyncio.CancelledError:
            pass
    await telegram_polling.stop()
    logger.info("Telegram 轮询服务已停止")
    await redis_client.disconnect()
    scheduler.shutdown()
    logger.info("服务已关闭")

# 创建FastAPI应用
app = FastAPI(
    title="AI自动化订阅助手",
    description="基于FastAPI、OpenAI、Redis和Docker的自动化订阅管理系统",
    version="1.0.0",
    lifespan=lifespan
)

# 配置CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 限流中间件 (在CORS之后，路由之前)
app.add_middleware(RateLimitMiddleware, max_requests=60, window_seconds=60)

# 注册路由
app.include_router(subscriptions.router, prefix="/api/v1/subscriptions", tags=["订阅管理"])
app.include_router(webhooks.router, prefix="/api/v1/webhooks", tags=["Webhook"])
app.include_router(health.router, prefix="/api/v1/health", tags=["健康检查"])
app.include_router(history.router, prefix="/api/v1/history", tags=["历史记录"])
app.include_router(rag.router, prefix="/api/v1/rag", tags=["RAG查询"])
app.include_router(lingowhale.router, prefix="/api/v1/lingowhale", tags=["语鲸"])
app.include_router(runs.router, prefix="/api/v1/runs", tags=["运行快照"])

@app.get("/")
async def root():
    """
    根路径，返回服务信息
    """
    return {
        "service": "AI自动化订阅助手",
        "version": "1.0.0",
        "docs": "/docs",
        "redoc": "/redoc"
    }

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "app.main:app",
        host=settings.HOST,
        port=settings.PORT,
        reload=settings.DEBUG
    )