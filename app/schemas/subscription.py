from pydantic import BaseModel, Field, validator
from typing import Optional, Dict, Any, List
from datetime import datetime
from enum import Enum

from app.models.subscription import SubscriptionType, SubscriptionStatus, NotificationMethod

class SubscriptionTypeEnum(str, Enum):
    """订阅类型枚举（Pydantic版本）"""
    NEWS = "news"
    WEATHER = "weather"
    STOCK = "stock"
    CUSTOM = "custom"
    REMINDER = "reminder"
    DATA_SYNC = "data_sync"
    MONITORING = "monitoring"
    FOLO = "folo"
    LINGOWHALE = "lingowhale"
    RSS = "rss"
    DIGEST_POOL = "digest_pool"

class SubscriptionStatusEnum(str, Enum):
    """订阅状态枚举（Pydantic版本）"""
    PENDING = "pending"
    ACTIVE = "active"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"
    RETRYING = "retrying"
    CANCELLED = "cancelled"
    PAUSED = "paused"

class NotificationMethodEnum(str, Enum):
    """通知方式枚举（Pydantic版本）"""
    TELEGRAM = "telegram"
    WEBHOOK = "webhook"
    EMAIL = "email"
    SMS = "sms"
    WEBSOCKET = "websocket"

class SubscriptionBase(BaseModel):
    """订阅基础模型"""
    name: str = Field(..., min_length=1, max_length=100, description="订阅名称")
    description: Optional[str] = Field(None, max_length=500, description="订阅描述")
    type: SubscriptionTypeEnum = Field(SubscriptionTypeEnum.CUSTOM, description="订阅类型")
    config: Dict[str, Any] = Field(default_factory=dict, description="订阅配置")
    webhook_url: Optional[str] = Field(None, description="Webhook URL")
    notification_method: NotificationMethodEnum = Field(NotificationMethodEnum.WEBHOOK, description="通知方式")
    cron_expression: Optional[str] = Field(None, description="Cron表达式，用于定时触发")
    max_retries: int = Field(3, ge=0, le=10, description="最大重试次数")
    ai_style: str = Field("normal", description="AI生成风格: concise/normal/detailed/humorous")
    ai_temperature: Optional[float] = Field(None, ge=0, le=2, description="AI温度(覆盖默认)")
    ai_prompt_template: Optional[str] = Field(None, description="自定义prompt模板(覆盖风格预设)")
    metadata: Dict[str, Any] = Field(default_factory=dict, description="元数据")
    tags: List[str] = Field(default_factory=list, description="标签")

class SubscriptionCreate(SubscriptionBase):
    """创建订阅请求模型"""
    pass

class SubscriptionUpdate(BaseModel):
    """更新订阅请求模型"""
    name: Optional[str] = Field(None, min_length=1, max_length=100, description="订阅名称")
    description: Optional[str] = Field(None, max_length=500, description="订阅描述")
    type: Optional[SubscriptionTypeEnum] = Field(None, description="订阅类型")
    config: Optional[Dict[str, Any]] = Field(None, description="订阅配置")
    webhook_url: Optional[str] = Field(None, description="Webhook URL")
    notification_method: Optional[NotificationMethodEnum] = Field(None, description="通知方式")
    cron_expression: Optional[str] = Field(None, description="Cron表达式")
    status: Optional[SubscriptionStatusEnum] = Field(None, description="订阅状态")
    max_retries: Optional[int] = Field(None, ge=0, le=10, description="最大重试次数")
    ai_style: Optional[str] = Field(None, description="AI生成风格")
    ai_temperature: Optional[float] = Field(None, ge=0, le=2, description="AI温度")
    ai_prompt_template: Optional[str] = Field(None, description="自定义prompt模板")
    metadata: Optional[Dict[str, Any]] = Field(None, description="元数据")
    tags: Optional[List[str]] = Field(None, description="标签")

class SubscriptionResponse(SubscriptionBase):
    """订阅响应模型"""
    id: str = Field(..., description="订阅ID")
    status: SubscriptionStatusEnum = Field(..., description="订阅状态")
    created_at: datetime = Field(..., description="创建时间")
    updated_at: datetime = Field(..., description="更新时间")
    next_run_at: Optional[datetime] = Field(None, description="下次运行时间")
    last_run_at: Optional[datetime] = Field(None, description="上次运行时间")
    retry_count: int = Field(0, ge=0, description="重试次数")
    
    class Config:
        from_attributes = True

class SubscriptionListResponse(BaseModel):
    """订阅列表响应模型"""
    total: int = Field(..., description="总记录数")
    page: int = Field(..., description="当前页码")
    page_size: int = Field(..., description="每页大小")
    items: List[SubscriptionResponse] = Field(..., description="订阅列表")

class WebhookPayload(BaseModel):
    """Webhook请求负载模型"""
    subscription_id: str = Field(..., description="订阅ID")
    event_type: str = Field(..., description="事件类型")
    data: Dict[str, Any] = Field(..., description="事件数据")
    timestamp: datetime = Field(default_factory=datetime.now, description="时间戳")
    signature: Optional[str] = Field(None, description="签名（用于验证）")

class NotificationPayload(BaseModel):
    """通知负载模型"""
    subscription_id: str = Field(..., description="订阅ID")
    type: str = Field(..., description="通知类型")
    data: Dict[str, Any] = Field(..., description="通知数据")
    timestamp: datetime = Field(default_factory=datetime.now, description="时间戳")
    metadata: Dict[str, Any] = Field(default_factory=dict, description="元数据")

class HealthCheckResponse(BaseModel):
    """健康检查响应模型"""
    status: str = Field(..., description="服务状态")
    version: str = Field(..., description="服务版本")
    timestamp: datetime = Field(..., description="检查时间")
    redis_connected: bool = Field(..., description="Redis连接状态")
    queue_status: Dict[str, int] = Field(..., description="队列状态")
    uptime: float = Field(..., description="运行时间（秒）")