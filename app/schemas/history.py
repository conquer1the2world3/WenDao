from pydantic import BaseModel, Field
from typing import Any, Dict, List, Optional
from datetime import datetime


class HistoryItem(BaseModel):
    """单条推送历史"""
    id: str = Field(..., description="历史记录ID")
    subscription_id: str = Field(..., description="订阅ID")
    subscription_name: str = Field("", description="订阅名称")
    source: str = Field("", description="数据来源")
    ai_style: str = Field("normal", description="AI风格")
    ai_summary: str = Field("", description="AI生成摘要")
    items: List[Dict[str, Any]] = Field(default_factory=list, description="推送内容条目")
    items_count: int = Field(0, description="条目数")
    telegraph_url: Optional[str] = Field(None, description="Telegraph页面链接")
    telegram_message_ids: List[int] = Field(default_factory=list, description="Telegram消息ID列表")
    created_at: str = Field("", description="推送时间")


class HistoryListResponse(BaseModel):
    """历史列表响应"""
    total: int = Field(0, description="总记录数")
    page: int = Field(1, description="当前页码")
    page_size: int = Field(20, description="每页大小")
    items: List[HistoryItem] = Field(default_factory=list, description="历史记录列表")
