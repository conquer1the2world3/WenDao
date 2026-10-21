from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Dict, List, Optional
import uuid

class SubscriptionStatus(str, Enum):
    """订阅状态枚举"""
    PENDING = "pending"       # 待处理
    ACTIVE = "active"         # 活跃
    PROCESSING = "processing" # 处理中
    COMPLETED = "completed"   # 已完成
    FAILED = "failed"         # 失败
    RETRYING = "retrying"     # 重试中
    CANCELLED = "cancelled"   # 已取消
    PAUSED = "paused"         # 已暂停

class SubscriptionType(str, Enum):
    """订阅类型枚举"""
    NEWS = "news"                   # 新闻
    WEATHER = "weather"             # 天气
    STOCK = "stock"                 # 股票
    CUSTOM = "custom"               # 自定义
    REMINDER = "reminder"           # 提醒
    DATA_SYNC = "data_sync"         # 数据同步
    MONITORING = "monitoring"       # 监控
    FOLO = "folo"                   # Folo RSS 订阅
    LINGOWHALE = "lingowhale"       # 语鲸 (lingowhale.com) 每日专属日报
    RSS = "rss"                     # 通用 RSS 订阅（RSSHub / 任意 RSS/Atom 源）

class NotificationMethod(str, Enum):
    """通知方式"""
    TELEGRAM = "telegram"
    WEBHOOK = "webhook"
    EMAIL = "email"
    SMS = "sms"
    WEBSOCKET = "websocket"

@dataclass
class Subscription:
    """订阅模型"""
    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    name: str = ""
    description: Optional[str] = None
    type: SubscriptionType = SubscriptionType.CUSTOM
    status: SubscriptionStatus = SubscriptionStatus.PENDING
    config: Dict[str, Any] = field(default_factory=dict)
    webhook_url: Optional[str] = None
    notification_method: NotificationMethod = NotificationMethod.WEBHOOK
    cron_expression: Optional[str] = None  # 定时触发表达式
    ai_style: str = "normal"  # concise / normal / detailed / humorous
    ai_temperature: Optional[float] = None  # 覆盖默认温度
    ai_prompt_template: Optional[str] = None  # 自定义prompt模板
    created_at: datetime = field(default_factory=datetime.now)
    updated_at: datetime = field(default_factory=datetime.now)
    next_run_at: Optional[datetime] = None
    last_run_at: Optional[datetime] = None
    retry_count: int = 0
    max_retries: int = 3
    metadata: Dict[str, Any] = field(default_factory=dict)
    tags: List[str] = field(default_factory=list)
    
    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Subscription":
        """从字典恢复订阅对象"""
        if not data:
            return cls()
        sub = cls(
            id=data.get("id", str(uuid.uuid4())),
            name=data.get("name", ""),
            description=data.get("description"),
            type=SubscriptionType(data.get("type", "custom")),
            config=data.get("config", {}),
            webhook_url=data.get("webhook_url"),
            notification_method=NotificationMethod(data.get("notification_method", "webhook")),
            cron_expression=data.get("cron_expression"),
            ai_style=data.get("ai_style", "normal"),
            ai_temperature=data.get("ai_temperature"),
            ai_prompt_template=data.get("ai_prompt_template"),
            max_retries=data.get("max_retries", 3),
            metadata=data.get("metadata", {}),
            tags=data.get("tags", []),
        )
        if data.get("status"):
            sub.status = SubscriptionStatus(data["status"])
        if data.get("created_at"):
            sub.created_at = datetime.fromisoformat(data["created_at"])
        if data.get("updated_at"):
            sub.updated_at = datetime.fromisoformat(data["updated_at"])
        if data.get("next_run_at"):
            sub.next_run_at = datetime.fromisoformat(data["next_run_at"])
        if data.get("last_run_at"):
            sub.last_run_at = datetime.fromisoformat(data["last_run_at"])
        sub.retry_count = data.get("retry_count", 0)
        return sub

    def to_dict(self) -> Dict[str, Any]:
        """转换为字典"""
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "type": self.type.value,
            "status": self.status.value,
            "config": self.config,
            "webhook_url": self.webhook_url,
            "notification_method": self.notification_method.value,
            "cron_expression": self.cron_expression,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
            "next_run_at": self.next_run_at.isoformat() if self.next_run_at else None,
            "last_run_at": self.last_run_at.isoformat() if self.last_run_at else None,
            "retry_count": self.retry_count,
            "max_retries": self.max_retries,
            "metadata": self.metadata,
            "tags": self.tags,
            "ai_style": self.ai_style,
            "ai_temperature": self.ai_temperature,
            "ai_prompt_template": self.ai_prompt_template
        }