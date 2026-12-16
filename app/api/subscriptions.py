from fastapi import APIRouter, HTTPException, Depends, Query, status
from pydantic import BaseModel, Field
from typing import Any, Dict, List, Optional
import uuid
import logging
from datetime import datetime

from app.schemas.subscription import (
    SubscriptionCreate,
    SubscriptionUpdate,
    SubscriptionResponse,
    SubscriptionListResponse
)
from app.services.presets import (
    build_subscription_body_from_preset,
    list_presets,
    match_presets,
)
from app.services.subscription_service import SubscriptionService
from app.core.redis_client import redis_client
from app.models.subscription import Subscription, SubscriptionStatus
from app.api.auth import require_api_key

logger = logging.getLogger(__name__)

router = APIRouter()
subscription_service = SubscriptionService()


def _enum_value(val) -> str:
    return val.value if hasattr(val, "value") else str(val)


def _build_subscription_payload(subscription_obj: Subscription) -> dict:
    return {
        "id": subscription_obj.id,
        "name": subscription_obj.name,
        "type": _enum_value(subscription_obj.type),
        "config": subscription_obj.config,
        "webhook_url": subscription_obj.webhook_url,
        "notification_method": _enum_value(subscription_obj.notification_method),
        "cron_expression": subscription_obj.cron_expression,
        "ai_style": subscription_obj.ai_style,
        "ai_temperature": subscription_obj.ai_temperature,
        "ai_prompt_template": subscription_obj.ai_prompt_template,
    }


@router.post("/", response_model=SubscriptionResponse, status_code=status.HTTP_201_CREATED)
async def create_subscription(subscription: SubscriptionCreate, _=Depends(require_api_key)):
    try:
        subscription_id = str(uuid.uuid4())
        subscription_obj = Subscription(
            id=subscription_id,
            name=subscription.name,
            description=subscription.description,
            type=subscription.type,
            config=subscription.config,
            webhook_url=subscription.webhook_url,
            notification_method=subscription.notification_method,
            cron_expression=subscription.cron_expression,
            max_retries=subscription.max_retries,
            metadata=subscription.metadata,
            tags=subscription.tags,
            ai_style=subscription.ai_style,
            ai_temperature=subscription.ai_temperature,
            ai_prompt_template=subscription.ai_prompt_template,
        )

        # 持久化到Redis
        await redis_client.save_subscription_data(subscription_id, subscription_obj.to_dict())

        subscription_data = _build_subscription_payload(subscription_obj)

        if subscription.cron_expression:
            await redis_client.save_cron_subscription(
                subscription_id,
                subscription.cron_expression,
                subscription_data
            )

        result = await subscription_service.create_subscription(subscription_data)

        if not result.get("success"):
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=result.get("error", "创建订阅失败")
            )

        return subscription_obj.to_dict()

    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"创建订阅失败: {str(e)}"
        )


@router.get("/", response_model=SubscriptionListResponse)
async def list_subscriptions(
    page: int = Query(1, ge=1, description="页码"),
    page_size: int = Query(20, ge=1, le=100, description="每页大小"),
    filter_status: Optional[str] = Query(None, alias="status", description="按状态筛选"),
    filter_type: Optional[str] = Query(None, alias="type", description="按类型筛选")
):
    try:
        ids = await redis_client.get_all_subscription_ids()
        all_subs = []
        for sub_id in ids:
            data = await redis_client.get_subscription_data(sub_id)
            if not data:
                continue
            try:
                sub = Subscription.from_dict(data)
            except (ValueError, KeyError) as e:
                logger.warning(f"跳过无效订阅 {sub_id}: {e}")
                continue
            all_subs.append(sub)

        if filter_status:
            all_subs = [s for s in all_subs if s.status.value == filter_status]
        if filter_type:
            all_subs = [s for s in all_subs if s.type.value == filter_type]

        total = len(all_subs)
        start = (page - 1) * page_size
        end = start + page_size
        paginated = all_subs[start:end]

        return SubscriptionListResponse(
            total=total,
            page=page,
            page_size=page_size,
            items=[s.to_dict() for s in paginated]
        )

    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"获取订阅列表失败: {str(e)}"
        )


class CreateFromPresetRequest(BaseModel):
    preset_id: str = Field(..., description="预设 ID")
    name: Optional[str] = Field(None, max_length=100, description="覆盖订阅名称")
    cron_expression: Optional[str] = Field(None, description="覆盖 Cron 表达式")
    ai_style: Optional[str] = Field(None, description="覆盖 AI 风格")
    notification_method: Optional[str] = Field(None, description="覆盖通知方式")
    config_overrides: Dict[str, Any] = Field(default_factory=dict, description="合并覆盖 config 字段")


@router.get("/presets", response_model=dict)
async def get_subscription_presets(
    q: str = Query("", description="按中英文兴趣关键词匹配推荐预设"),
    limit: int = Query(10, ge=1, le=20),
):
    items = match_presets(q, limit=limit) if q.strip() else list_presets()[:limit]
    return {"total": len(items), "items": items}


@router.post("/from-preset", response_model=SubscriptionResponse, status_code=status.HTTP_201_CREATED)
async def create_subscription_from_preset(req: CreateFromPresetRequest, _=Depends(require_api_key)):
    body = build_subscription_body_from_preset(
        req.preset_id,
        name=req.name,
        cron_expression=req.cron_expression,
        ai_style=req.ai_style,
        notification_method=req.notification_method,
        config_overrides=req.config_overrides or None,
    )
    if not body:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"未找到预设: {req.preset_id}",
        )
    sub_create = SubscriptionCreate(**body)
    return await create_subscription(sub_create)


@router.get("/{subscription_id}", response_model=SubscriptionResponse)
async def get_subscription(subscription_id: str):
    raw = await redis_client.get_subscription_data(subscription_id)
    if not raw:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="订阅不存在"
        )

    subscription = Subscription.from_dict(raw)

    redis_status = await redis_client.get_subscription_status(subscription_id)
    if redis_status:
        subscription.status = SubscriptionStatus(redis_status.get("status", "pending"))
        subscription.retry_count = redis_status.get("retry_count", 0)

    return subscription.to_dict()


@router.put("/{subscription_id}", response_model=SubscriptionResponse)
async def update_subscription(
    subscription_id: str,
    subscription_update: SubscriptionUpdate,
    _=Depends(require_api_key),
):
    raw = await redis_client.get_subscription_data(subscription_id)
    if not raw:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="订阅不存在"
        )

    subscription = Subscription.from_dict(raw)

    update_data = subscription_update.dict(exclude_unset=True)
    for field, value in update_data.items():
        if not hasattr(subscription, field):
            continue
        if field == "cron_expression":
            subscription.cron_expression = value or None
        elif field == "webhook_url":
            subscription.webhook_url = value or None
        elif value is not None:
            setattr(subscription, field, value)

    subscription.updated_at = datetime.now()

    await redis_client.save_subscription_data(subscription_id, subscription.to_dict())

    # 同步定时任务快照，避免 cron_subscriptions 保留旧配置
    if subscription.cron_expression and subscription.status not in (
        SubscriptionStatus.PAUSED,
        SubscriptionStatus.CANCELLED,
    ):
        await redis_client.save_cron_subscription(
            subscription_id,
            subscription.cron_expression,
            _build_subscription_payload(subscription),
        )
    else:
        await redis_client.remove_cron_subscription(subscription_id)

    # 清除AI内容缓存，下次触发时重新用新配置生成
    await redis_client.clear_cache_pattern(f"cache:ai:{subscription_id}:*")

    if subscription_update.status:
        await redis_client.set_subscription_status(
            subscription_id,
            subscription_update.status.value
        )

    return subscription.to_dict()


@router.delete("/{subscription_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_subscription(subscription_id: str, _=Depends(require_api_key)):
    raw = await redis_client.get_subscription_data(subscription_id)
    if not raw:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="订阅不存在"
        )

    await redis_client.redis.delete(f"subscription:{subscription_id}:data")
    await redis_client.clear_retry_count(subscription_id)
    await redis_client.remove_cron_subscription(subscription_id)
    await redis_client.remove_subscription_id(subscription_id)


@router.post("/{subscription_id}/trigger", response_model=dict)
async def trigger_subscription(subscription_id: str, _=Depends(require_api_key)):
    raw = await redis_client.get_subscription_data(subscription_id)
    if not raw:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="订阅不存在"
        )

    subscription = Subscription.from_dict(raw)

    # 手动触发时清除旧缓存，确保重新AI生成
    await redis_client.clear_cache_pattern(f"cache:ai:{subscription_id}:*")

    subscription_data = _build_subscription_payload(subscription)

    result = await subscription_service.create_subscription(subscription_data)

    if not result.get("success"):
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=result.get("error", "触发订阅失败")
        )

    return {
        "message": "订阅已触发，正在处理中",
        "subscription_id": subscription_id
    }


@router.get("/{subscription_id}/status", response_model=dict)
async def get_subscription_status(subscription_id: str):
    raw = await redis_client.get_subscription_data(subscription_id)
    if not raw:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="订阅不存在"
        )

    status_data = await redis_client.get_subscription_status(subscription_id)
    if not status_data:
        status_data = {
            "status": "unknown",
            "message": "未找到状态信息"
        }

    return {
        "subscription_id": subscription_id,
        "status": status_data
    }


@router.post("/{subscription_id}/retry", response_model=dict)
async def retry_subscription(subscription_id: str, _=Depends(require_api_key)):
    raw = await redis_client.get_subscription_data(subscription_id)
    if not raw:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="订阅不存在"
        )

    subscription = Subscription.from_dict(raw)

    await redis_client.clear_retry_count(subscription_id)

    # 重试时清除旧缓存，确保重新AI生成
    await redis_client.clear_cache_pattern(f"cache:ai:{subscription_id}:*")

    subscription_data = _build_subscription_payload(subscription)

    result = await subscription_service.create_subscription(subscription_data)

    if not result.get("success"):
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=result.get("error", "重试订阅失败")
        )

    return {
        "message": "订阅已加入重试队列",
        "subscription_id": subscription_id
    }
