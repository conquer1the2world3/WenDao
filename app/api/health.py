"""WenDao v2.0 Health Check API (/api/v1/health) with PostgreSQL + pgvector status."""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone

import psutil
from fastapi import APIRouter, HTTPException

from app.core.config import settings
from app.core.database import check_db_health
from app.core.redis_client import redis_client
from app.schemas.v2 import HealthV2Response
from app.services.ai_tokens import get_usage_snapshot

router = APIRouter()
logger = logging.getLogger(__name__)

_start_time = time.time()


@router.get("/", response_model=HealthV2Response)
@router.get("", response_model=HealthV2Response, include_in_schema=False)
async def health_check():
    """Health check endpoint with Redis, PostgreSQL, and pgvector status."""
    try:
        redis_connected = False
        queue_status = {}

        if redis_client.redis:
            try:
                await redis_client.redis.ping()
                redis_connected = True
                subscription_queue_len = await redis_client.redis.llen(settings.REDIS_SUBSCRIPTION_QUEUE)
                notification_queue_len = await redis_client.redis.llen(settings.REDIS_NOTIFICATION_QUEUE)
                queue_status = {
                    "subscription_queue": subscription_queue_len,
                    "notification_queue": notification_queue_len,
                }
            except Exception as e:
                logger.error(f"Redis连接检查失败: {e}")
                redis_connected = False

        postgres_connected, pgvector_enabled = await check_db_health()
        uptime = time.time() - _start_time
        healthy = redis_connected and postgres_connected

        return HealthV2Response(
            status="healthy" if healthy else "degraded",
            version=settings.VERSION,
            timestamp=datetime.now(timezone.utc),
            redis_connected=redis_connected,
            postgres_connected=postgres_connected,
            pgvector_enabled=pgvector_enabled,
            queue_status=queue_status,
            uptime=uptime,
        )
    except Exception as e:
        logger.error(f"健康检查失败: {e}")
        raise HTTPException(status_code=500, detail=f"健康检查失败: {str(e)}")


@router.get("/detailed")
async def detailed_health_check():
    """Detailed health check including system, Redis, PostgreSQL + pgvector, and AI usage."""
    try:
        cpu_percent = psutil.cpu_percent(interval=0.1)
        memory_info = psutil.virtual_memory()
        disk_info = psutil.disk_usage("/")
        process = psutil.Process()
        process_memory = process.memory_info()
        net_io = psutil.net_io_counters()

        redis_status = "unknown"
        redis_info = {}
        if redis_client.redis:
            try:
                await redis_client.redis.ping()
                redis_status = "connected"
                info = await redis_client.redis.info()
                redis_info = {
                    "version": info.get("redis_version"),
                    "uptime": info.get("uptime_in_seconds"),
                    "connected_clients": info.get("connected_clients"),
                    "used_memory": info.get("used_memory_human"),
                }
                redis_info["queues"] = {
                    "subscription_queue": await redis_client.redis.llen(settings.REDIS_SUBSCRIPTION_QUEUE),
                    "notification_queue": await redis_client.redis.llen(settings.REDIS_NOTIFICATION_QUEUE),
                }
            except Exception as e:
                redis_status = f"error: {str(e)}"
        else:
            redis_status = "not_initialized"

        postgres_connected, pgvector_enabled = await check_db_health()

        return {
            "status": "healthy" if (redis_status == "connected" and postgres_connected) else "degraded",
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "system": {
                "cpu_percent": cpu_percent,
                "memory": {
                    "total": memory_info.total,
                    "available": memory_info.available,
                    "percent": memory_info.percent,
                    "used": memory_info.used,
                },
                "disk": {
                    "total": disk_info.total,
                    "used": disk_info.used,
                    "free": disk_info.free,
                    "percent": disk_info.percent,
                },
            },
            "process": {
                "pid": process.pid,
                "memory_rss": process_memory.rss,
                "memory_vms": process_memory.vms,
                "cpu_percent": process.cpu_percent(),
                "create_time": process.create_time(),
            },
            "network": {
                "bytes_sent": net_io.bytes_sent,
                "bytes_recv": net_io.bytes_recv,
                "packets_sent": net_io.packets_sent,
                "packets_recv": net_io.packets_recv,
            },
            "redis": {"status": redis_status, "info": redis_info},
            "postgres": {
                "connected": postgres_connected,
                "pgvector_enabled": pgvector_enabled,
            },
            "application": {
                "name": settings.APP_NAME,
                "version": settings.VERSION,
                "uptime": time.time() - _start_time,
                "debug_mode": settings.DEBUG,
            },
            "ai_usage": get_usage_snapshot(),
        }
    except Exception as e:
        logger.error(f"详细健康检查失败: {e}")
        return {
            "status": "unhealthy",
            "error": str(e),
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }


@router.get("/readiness")
async def readiness_probe():
    dependencies = []
    redis_ok = False
    if redis_client.redis:
        try:
            await redis_client.redis.ping()
            redis_ok = True
            dependencies.append({"redis": "ready"})
        except Exception as e:
            dependencies.append({"redis": f"not_ready: {str(e)}"})
    else:
        dependencies.append({"redis": "not_initialized"})

    pg_ok, pgv_ok = await check_db_health()
    dependencies.append({"postgres": "ready" if pg_ok else "not_ready"})
    dependencies.append({"pgvector": "ready" if pgv_ok else "not_ready"})

    return {
        "status": "ready" if (redis_ok and pg_ok) else "not_ready",
        "dependencies": dependencies,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


@router.get("/liveness")
async def liveness_probe():
    return {"status": "alive", "timestamp": datetime.now(timezone.utc).isoformat()}


@router.get("/metrics")
async def metrics():
    subscription_queue_len = 0
    notification_queue_len = 0
    if redis_client.redis:
        try:
            subscription_queue_len = await redis_client.redis.llen(settings.REDIS_SUBSCRIPTION_QUEUE)
            notification_queue_len = await redis_client.redis.llen(settings.REDIS_NOTIFICATION_QUEUE)
        except Exception:
            pass
    return {
        "metrics": {
            "queues": {
                "subscription_queue": subscription_queue_len,
                "notification_queue": notification_queue_len,
            },
            "uptime": time.time() - _start_time,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
    }
