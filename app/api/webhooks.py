from fastapi import APIRouter, HTTPException, Request, status
import hashlib
import hmac
import json
import logging
from datetime import datetime

from app.schemas.subscription import WebhookPayload
from app.core.redis_client import redis_client
from app.services.ai_service import AIService

router = APIRouter()
logger = logging.getLogger(__name__)
ai_service = AIService()

@router.post("/receive")
async def receive_webhook(request: Request):
    """
    接收外部Webhook通知
    """
    try:
        # 获取请求数据
        body = await request.body()
        data = json.loads(body) if body else {}
        
        # 获取请求头
        headers = dict(request.headers)
        
        # 记录Webhook接收
        logger.info(f"收到Webhook请求: {data.get('event_type', 'unknown')}")
        
        # 验证签名（如果有）
        signature = headers.get("x-webhook-signature")
        if signature:
            # 这里应该验证签名，示例中跳过
            pass
        
        # 处理Webhook事件
        event_type = data.get("event_type", "unknown")
        subscription_id = data.get("subscription_id")
        
        if not subscription_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="缺少subscription_id"
            )
        
        # 根据事件类型处理
        if event_type == "subscription_created":
            await handle_subscription_created(data)
        elif event_type == "subscription_updated":
            await handle_subscription_updated(data)
        elif event_type == "subscription_cancelled":
            await handle_subscription_cancelled(data)
        elif event_type == "data_updated":
            await handle_data_updated(data)
        elif event_type == "error_occurred":
            await handle_error_occurred(data)
        else:
            await handle_generic_event(data)
        
        return {
            "status": "success",
            "message": "Webhook接收成功",
            "event_type": event_type,
            "timestamp": datetime.now().isoformat()
        }
        
    except json.JSONDecodeError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="无效的JSON数据"
        )
    except Exception as e:
        logger.error(f"处理Webhook失败: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"处理Webhook失败: {str(e)}"
        )

async def handle_subscription_created(data: dict):
    """处理订阅创建事件"""
    subscription_id = data.get("subscription_id")
    logger.info(f"处理订阅创建: {subscription_id}")
    
    # 更新Redis状态
    await redis_client.set_subscription_status(
        subscription_id,
        "active",
        {
            "event": "subscription_created",
            "data": data.get("data", {}),
            "timestamp": datetime.now().isoformat()
        }
    )
    
    # 可以触发AI生成欢迎消息
    ai_result = await ai_service.generate_smart_reply({
        "type": "subscription_created",
        "data": data
    })
    
    if ai_result.get("success"):
        logger.info(f"AI生成回复: {ai_result.get('reply')}")

async def handle_subscription_updated(data: dict):
    """处理订阅更新事件"""
    subscription_id = data.get("subscription_id")
    logger.info(f"处理订阅更新: {subscription_id}")
    
    await redis_client.set_subscription_status(
        subscription_id,
        "active",
        {
            "event": "subscription_updated",
            "data": data.get("data", {}),
            "timestamp": datetime.now().isoformat()
        }
    )

async def handle_subscription_cancelled(data: dict):
    """处理订阅取消事件"""
    subscription_id = data.get("subscription_id")
    logger.info(f"处理订阅取消: {subscription_id}")
    
    await redis_client.set_subscription_status(
        subscription_id,
        "cancelled",
        {
            "event": "subscription_cancelled",
            "data": data.get("data", {}),
            "timestamp": datetime.now().isoformat()
        }
    )

async def handle_data_updated(data: dict):
    """处理数据更新事件"""
    subscription_id = data.get("subscription_id")
    logger.info(f"处理数据更新: {subscription_id}")
    
    # 将数据更新事件加入通知队列
    notification_data = {
        "subscription_id": subscription_id,
        "type": "data_updated",
        "data": data.get("data", {}),
        "webhook_url": data.get("webhook_url"),
        "timestamp": datetime.now().isoformat()
    }
    
    await redis_client.enqueue_notification(notification_data)

async def handle_error_occurred(data: dict):
    """处理错误事件"""
    subscription_id = data.get("subscription_id")
    error_info = data.get("error", {})
    logger.error(f"处理错误事件: {subscription_id} - {error_info}")
    
    await redis_client.set_subscription_status(
        subscription_id,
        "failed",
        {
            "event": "error_occurred",
            "error": error_info,
            "timestamp": datetime.now().isoformat()
        }
    )

async def handle_generic_event(data: dict):
    """处理通用事件"""
    subscription_id = data.get("subscription_id")
    event_type = data.get("event_type", "generic")
    logger.info(f"处理通用事件: {subscription_id} - {event_type}")
    
    await redis_client.set_subscription_status(
        subscription_id,
        "active",
        {
            "event": event_type,
            "data": data.get("data", {}),
            "timestamp": datetime.now().isoformat()
        }
    )

@router.post("/test")
async def test_webhook(payload: WebhookPayload):
    """
    测试Webhook端点
    """
    try:
        logger.info(f"收到测试Webhook: {payload.event_type} - {payload.subscription_id}")
        
        # 验证签名（如果有）
        if payload.signature:
            # 这里应该验证签名
            pass
        
        # 返回接收确认
        return {
            "status": "success",
            "message": "测试Webhook接收成功",
            "subscription_id": payload.subscription_id,
            "event_type": payload.event_type,
            "received_at": datetime.now().isoformat()
        }
        
    except Exception as e:
        logger.error(f"测试Webhook失败: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"测试Webhook失败: {str(e)}"
        )

@router.get("/status")
async def webhook_status():
    """
    获取Webhook服务状态
    """
    try:
        # 检查Redis连接
        redis_status = "connected" if redis_client.redis else "disconnected"
        
        return {
            "status": "healthy",
            "service": "webhook_receiver",
            "redis": redis_status,
            "timestamp": datetime.now().isoformat()
        }
        
    except Exception as e:
        logger.error(f"获取Webhook状态失败: {e}")
        return {
            "status": "unhealthy",
            "error": str(e),
            "timestamp": datetime.now().isoformat()
        }

@router.post("/callback/{subscription_id}")
async def callback_webhook(subscription_id: str, request: Request):
    """
    回调Webhook端点
    """
    try:
        # 获取回调数据
        body = await request.body()
        data = json.loads(body) if body else {}
        
        logger.info(f"收到回调Webhook: {subscription_id}")
        
        # 处理回调数据
        # 这里可以根据业务需求处理回调，例如更新订阅状态
        
        await redis_client.set_subscription_status(
            subscription_id,
            "callback_received",
            {
                "callback_data": data,
                "timestamp": datetime.now().isoformat()
            }
        )
        
        return {
            "status": "success",
            "message": "回调接收成功",
            "subscription_id": subscription_id,
            "timestamp": datetime.now().isoformat()
        }
        
    except Exception as e:
        logger.error(f"处理回调Webhook失败: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"处理回调Webhook失败: {str(e)}"
        )