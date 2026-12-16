from fastapi import APIRouter, HTTPException
import time
import psutil
import logging
from datetime import datetime

from app.core.redis_client import redis_client
from app.core.config import settings
from app.schemas.subscription import HealthCheckResponse
from app.services.ai_tokens import get_usage_snapshot

router = APIRouter()
logger = logging.getLogger(__name__)

# 应用启动时间
_start_time = time.time()

@router.get("/", response_model=HealthCheckResponse)
async def health_check():
    """
    健康检查端点
    """
    try:
        # 检查Redis连接
        redis_connected = False
        queue_status = {}
        
        if redis_client.redis:
            try:
                # 测试Redis连接
                await redis_client.redis.ping()
                redis_connected = True
                
                # 获取队列状态
                subscription_queue_len = await redis_client.redis.llen(settings.REDIS_SUBSCRIPTION_QUEUE)
                notification_queue_len = await redis_client.redis.llen(settings.REDIS_NOTIFICATION_QUEUE)
                
                queue_status = {
                    "subscription_queue": subscription_queue_len,
                    "notification_queue": notification_queue_len
                }
                
            except Exception as e:
                logger.error(f"Redis连接检查失败: {e}")
                redis_connected = False
        else:
            logger.warning("Redis客户端未初始化")
        
        # 计算运行时间
        uptime = time.time() - _start_time
        
        # 获取系统信息
        cpu_percent = psutil.cpu_percent(interval=0.1)
        memory_info = psutil.virtual_memory()
        
        return HealthCheckResponse(
            status="healthy" if redis_connected else "degraded",
            version=settings.VERSION,
            timestamp=datetime.now(),
            redis_connected=redis_connected,
            queue_status=queue_status,
            uptime=uptime
        )
        
    except Exception as e:
        logger.error(f"健康检查失败: {e}")
        raise HTTPException(
            status_code=500,
            detail=f"健康检查失败: {str(e)}"
        )

@router.get("/detailed")
async def detailed_health_check():
    """
    详细健康检查（包含系统信息）
    """
    try:
        # 系统信息
        cpu_percent = psutil.cpu_percent(interval=0.1)
        memory_info = psutil.virtual_memory()
        disk_info = psutil.disk_usage("/")
        
        # 进程信息
        process = psutil.Process()
        process_memory = process.memory_info()
        
        # 网络信息
        net_io = psutil.net_io_counters()
        
        # Redis状态
        redis_status = "unknown"
        redis_info = {}
        
        if redis_client.redis:
            try:
                await redis_client.redis.ping()
                redis_status = "connected"
                
                # 获取Redis信息
                info = await redis_client.redis.info()
                redis_info = {
                    "version": info.get("redis_version"),
                    "uptime": info.get("uptime_in_seconds"),
                    "connected_clients": info.get("connected_clients"),
                    "used_memory": info.get("used_memory_human"),
                    "total_connections_received": info.get("total_connections_received")
                }
                
                # 获取队列长度
                subscription_queue_len = await redis_client.redis.llen(settings.REDIS_SUBSCRIPTION_QUEUE)
                notification_queue_len = await redis_client.redis.llen(settings.REDIS_NOTIFICATION_QUEUE)
                
                redis_info["queues"] = {
                    "subscription_queue": subscription_queue_len,
                    "notification_queue": notification_queue_len
                }
                
            except Exception as e:
                redis_status = f"error: {str(e)}"
        else:
            redis_status = "not_initialized"
        
        return {
            "status": "healthy",
            "timestamp": datetime.now().isoformat(),
            "system": {
                "cpu_percent": cpu_percent,
                "memory": {
                    "total": memory_info.total,
                    "available": memory_info.available,
                    "percent": memory_info.percent,
                    "used": memory_info.used
                },
                "disk": {
                    "total": disk_info.total,
                    "used": disk_info.used,
                    "free": disk_info.free,
                    "percent": disk_info.percent
                }
            },
            "process": {
                "pid": process.pid,
                "memory_rss": process_memory.rss,
                "memory_vms": process_memory.vms,
                "cpu_percent": process.cpu_percent(),
                "create_time": process.create_time()
            },
            "network": {
                "bytes_sent": net_io.bytes_sent,
                "bytes_recv": net_io.bytes_recv,
                "packets_sent": net_io.packets_sent,
                "packets_recv": net_io.packets_recv
            },
            "redis": {
                "status": redis_status,
                "info": redis_info
            },
            "application": {
                "name": settings.APP_NAME,
                "version": settings.VERSION,
                "uptime": time.time() - _start_time,
                "debug_mode": settings.DEBUG
            },
            "ai_usage": get_usage_snapshot()
        }
        
    except Exception as e:
        logger.error(f"详细健康检查失败: {e}")
        return {
            "status": "unhealthy",
            "error": str(e),
            "timestamp": datetime.now().isoformat()
        }

@router.get("/readiness")
async def readiness_probe():
    """
    Kubernetes就绪探针
    """
    try:
        # 检查关键依赖
        dependencies = []
        
        # Redis就绪检查
        if redis_client.redis:
            try:
                await redis_client.redis.ping()
                dependencies.append({"redis": "ready"})
            except Exception as e:
                dependencies.append({"redis": f"not_ready: {str(e)}"})
        else:
            dependencies.append({"redis": "not_initialized"})
        
        # 检查所有依赖是否就绪
        all_ready = all("ready" in str(dep.values()) for dep in dependencies)
        
        return {
            "status": "ready" if all_ready else "not_ready",
            "dependencies": dependencies,
            "timestamp": datetime.now().isoformat()
        }
        
    except Exception as e:
        logger.error(f"就绪探针检查失败: {e}")
        return {
            "status": "not_ready",
            "error": str(e),
            "timestamp": datetime.now().isoformat()
        }

@router.get("/liveness")
async def liveness_probe():
    """
    Kubernetes存活探针
    """
    try:
        # 简单检查应用是否存活
        return {
            "status": "alive",
            "timestamp": datetime.now().isoformat()
        }
    except Exception as e:
        logger.error(f"存活探针检查失败: {e}")
        return {
            "status": "dead",
            "error": str(e),
            "timestamp": datetime.now().isoformat()
        }

@router.get("/metrics")
async def metrics():
    """
    应用指标端点
    """
    try:
        # 这里可以添加自定义指标
        # 例如：处理的任务数、成功率等
        
        # 获取Redis队列长度
        subscription_queue_len = 0
        notification_queue_len = 0
        
        if redis_client.redis:
            try:
                subscription_queue_len = await redis_client.redis.llen(settings.REDIS_SUBSCRIPTION_QUEUE)
                notification_queue_len = await redis_client.redis.llen(settings.REDIS_NOTIFICATION_QUEUE)
            except:
                pass
        
        return {
            "metrics": {
                "queues": {
                    "subscription_queue": subscription_queue_len,
                    "notification_queue": notification_queue_len
                },
                "uptime": time.time() - _start_time,
                "timestamp": datetime.now().isoformat()
            }
        }
        
    except Exception as e:
        logger.error(f"获取指标失败: {e}")
        return {
            "error": str(e),
            "timestamp": datetime.now().isoformat()
        }