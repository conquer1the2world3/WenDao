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
    DIGEST_POOL = "digest_pool"     # 综合图文资讯池（聚合多个图文订阅并跨源去重/统一评分推送）


class SubscriptionTrack(str, Enum):
    """订阅业务赛道分类：区分图文资讯池与独立多媒体/工具订阅"""
    POOL_AGGREGATOR = "pool_aggregator"  # 综合资讯池主任务
    POOL_SOURCE = "pool_source"          # 图文资讯采集源（可入池跨源去重）
    MULTIMEDIA = "multimedia"            # 多媒体订阅（播客/视频/图集等，独立管线另算）
    UTILITY = "utility"                  # 工具/事务订阅（提醒/天气/股票/监控等）


_MULTIMEDIA_FOLO_VIEWS = frozenset({
    "2", "3", "4",
    "picture", "pictures", "image", "images",
    "video", "videos",
    "audio", "audios",
})
_POOL_SOURCE_TYPES = frozenset({"news", "rss", "folo", "lingowhale"})


def classify_subscription_track(sub_type: Any, config: Optional[Dict[str, Any]] = None) -> SubscriptionTrack:
    """将订阅按内容形态划分为：资讯池主任务 / 资讯池源 / 多媒体 / 工具提醒。"""
    st = (sub_type.value if hasattr(sub_type, "value") else str(sub_type or "")).strip().lower()
    cfg = config or {}
    if st == "digest_pool":
        return SubscriptionTrack.POOL_AGGREGATOR

    explicit_track = str(cfg.get("track") or "").strip().lower()
    if explicit_track == SubscriptionTrack.MULTIMEDIA.value:
        return SubscriptionTrack.MULTIMEDIA
    if explicit_track == SubscriptionTrack.UTILITY.value:
        return SubscriptionTrack.UTILITY

    if st == "folo":
        view_raw = str(cfg.get("folo_view") or "").strip().lower()
        if view_raw in _MULTIMEDIA_FOLO_VIEWS:
            return SubscriptionTrack.MULTIMEDIA

    if st in _POOL_SOURCE_TYPES:
        return SubscriptionTrack.POOL_SOURCE
    return SubscriptionTrack.UTILITY


def get_subscription_pool_id(sub_data: Dict[str, Any]) -> str:
    """返回订阅所属资讯池 ID；多媒体、工具类或显式 standalone 订阅始终返回空串。"""
    cfg = sub_data.get("config") or {}
    if classify_subscription_track(sub_data.get("type"), cfg) != SubscriptionTrack.POOL_SOURCE:
        return ""
    if str(cfg.get("pool_role") or "").strip().lower() == "standalone":
        return ""
    return str(cfg.get("pool_id") or "").strip()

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