"""Pydantic v2 request/response schemas strictly matching docs/API_V2_SPEC.md."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, Field

from app.models.v2 import ContentCategory, ItemStatus, NotificationMethod, ProviderType


# ==================== Unified Error & Pagination ====================

class ErrorResponse(BaseModel):
    code: str
    detail: str
    fields: Dict[str, Any] = Field(default_factory=dict)


# ==================== Items ====================

class SourceRef(BaseModel):
    source_id: Optional[str] = None
    name: str
    provider: str


class FeedItemResponse(BaseModel):
    id: str
    category: str
    title: str
    summary: str
    url: str
    fallback_url: Optional[str] = None
    author: Optional[str] = None
    cover_image: Optional[str] = None
    sources: List[SourceRef] = Field(default_factory=list)
    merged_count: int = 1
    ai_score: Optional[float] = None
    ai_reason: Optional[str] = None
    ai_tags: List[str] = Field(default_factory=list)
    status: str
    is_read: bool
    is_starred: bool
    has_full_content: bool
    audio_meta: Optional[Dict[str, Any]] = None
    published_at: Optional[datetime] = None
    fetched_at: datetime


class FeedItemDetailResponse(FeedItemResponse):
    content: str = ""
    content_html: Optional[str] = None
    images: List[str] = Field(default_factory=list)
    viewpoints: List[str] = Field(default_factory=list)
    enriched_blocks: List[Dict[str, Any]] = Field(default_factory=list)


class ItemsPageResponse(BaseModel):
    total: int
    page: int
    page_size: int
    items: List[FeedItemResponse]


class CategoryStats(BaseModel):
    total: int = 0
    unread: int = 0
    today: int = 0


class ItemsStatsResponse(BaseModel):
    today_pushed: int = 0
    active_sources: int = 0
    unread_total: int = 0
    read_total: int = 0
    starred_total: int = 0
    by_category: Dict[str, CategoryStats] = Field(default_factory=dict)


class ItemPatchRequest(BaseModel):
    is_read: Optional[bool] = None
    is_starred: Optional[bool] = None
    status: Optional[ItemStatus] = None


class BatchReadRequest(BaseModel):
    item_ids: Optional[List[UUID]] = None
    category: Optional[ContentCategory] = None
    before: Optional[datetime] = None
    is_read: bool = True


class BatchReadResponse(BaseModel):
    updated: int


# ==================== Sources ====================

class SourceCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    provider: ProviderType
    category: Optional[ContentCategory] = None
    fetch_config: Dict[str, Any] = Field(default_factory=dict)
    fetch_cron: Optional[str] = None
    enabled: bool = True


class SourceUpdateRequest(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    provider: Optional[ProviderType] = None
    category: Optional[ContentCategory] = None
    fetch_config: Optional[Dict[str, Any]] = None
    fetch_cron: Optional[str] = None
    enabled: Optional[bool] = None


class SourceResponse(BaseModel):
    id: str
    name: str
    provider: str
    category: str
    fetch_config: Dict[str, Any] = Field(default_factory=dict)
    fetch_cron: Optional[str] = None
    enabled: bool
    last_fetched_at: Optional[datetime] = None
    last_status: Optional[str] = None
    last_error: Optional[str] = None
    last_fetched_count: int = 0
    created_at: datetime


class SourcesListResponse(BaseModel):
    total: int
    items: List[SourceResponse]


class SourceFetchResponse(BaseModel):
    source_id: str
    fetched: int
    inserted: int
    merged_duplicates: int
    duration_ms: int


class SourceFromPresetRequest(BaseModel):
    preset_id: str
    name: Optional[str] = None
    category: Optional[ContentCategory] = None
    fetch_cron: Optional[str] = None
    fetch_config_overrides: Dict[str, Any] = Field(default_factory=dict)


# ==================== Digests ====================

class DigestRuleCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    category: ContentCategory
    cron_expression: Optional[str] = None
    notification_method: NotificationMethod = NotificationMethod.TELEGRAM
    webhook_url: Optional[str] = None
    ai_style: Literal["concise", "normal", "detailed", "humorous"] = "normal"
    profile: Optional[str] = None
    enable_scoring: bool = True
    score_threshold: Optional[float] = None
    max_items: Optional[int] = None
    default_source_limit: Optional[int] = None
    topic_dedup: bool = True
    enable_enrichment: bool = True
    enrich_top_n: int = 5
    scoring_rubric: Optional[str] = None
    enabled: bool = True


class DigestRuleUpdateRequest(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    category: Optional[ContentCategory] = None
    cron_expression: Optional[str] = None
    notification_method: Optional[NotificationMethod] = None
    webhook_url: Optional[str] = None
    ai_style: Optional[Literal["concise", "normal", "detailed", "humorous"]] = None
    profile: Optional[str] = None
    enable_scoring: Optional[bool] = None
    score_threshold: Optional[float] = None
    max_items: Optional[int] = None
    default_source_limit: Optional[int] = None
    topic_dedup: Optional[bool] = None
    enable_enrichment: Optional[bool] = None
    enrich_top_n: Optional[int] = None
    scoring_rubric: Optional[str] = None
    enabled: Optional[bool] = None


class DigestRuleResponse(BaseModel):
    id: str
    name: str
    category: str
    cron_expression: Optional[str] = None
    notification_method: str
    webhook_url: Optional[str] = None
    ai_style: str
    profile: Optional[str] = None
    enable_scoring: bool
    score_threshold: Optional[float] = None
    max_items: Optional[int] = None
    default_source_limit: Optional[int] = None
    topic_dedup: bool
    enable_enrichment: bool
    enrich_top_n: int
    scoring_rubric: Optional[str] = None
    enabled: bool
    last_run_at: Optional[datetime] = None


class DigestRulesListResponse(BaseModel):
    total: int
    items: List[DigestRuleResponse]


class DigestTriggerRequest(BaseModel):
    fetch_first: bool = True
    async_mode: bool = True


class DigestRunResponse(BaseModel):
    id: str
    rule_id: Optional[str] = None
    category: str
    ai_summary: str
    telegraph_url: Optional[str] = None
    item_ids: List[str] = Field(default_factory=list)
    passed_item_ids: List[str] = Field(default_factory=list)
    source_stats: Dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class DigestRunDetailResponse(DigestRunResponse):
    items: List[FeedItemResponse] = Field(default_factory=list)
    passed_items: List[FeedItemResponse] = Field(default_factory=list)


class DigestRunsPageResponse(BaseModel):
    total: int
    page: int
    page_size: int
    items: List[DigestRunResponse]


# ==================== RAG v2 ====================

class RAGv2QueryRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=1000)
    category: Optional[ContentCategory] = None
    days: int = Field(default=14, ge=1, le=365)
    top_k: int = Field(default=6, ge=1, le=30)


class RAGv2SourceItem(BaseModel):
    item_id: str
    category: str
    title: str
    url: str
    source_names: List[str] = Field(default_factory=list)
    published_at: Optional[datetime] = None
    similarity: float


class RAGv2QueryResponse(BaseModel):
    answer: str
    tokens_used: int = 0
    sources: List[RAGv2SourceItem] = Field(default_factory=list)


class RAGv2StatsResponse(BaseModel):
    total_items: int
    indexed_items: int
    embedding_model: str
    embedding_dim: int


# ==================== Async Tasks ====================

class AsyncTaskResponse(BaseModel):
    task_id: str
    kind: str
    target_id: Optional[str] = None
    target_name: str
    status: Literal["running", "succeeded", "failed"]
    created_at: str
    started_at: str
    finished_at: Optional[str] = None
    result: Optional[Dict[str, Any]] = None
    error: Optional[str] = None


class AsyncTasksListResponse(BaseModel):
    total: int
    items: List[AsyncTaskResponse]


# ==================== Health v2 ====================

class HealthV2Response(BaseModel):
    status: str
    version: str
    timestamp: datetime
    redis_connected: bool
    postgres_connected: bool
    pgvector_enabled: bool
    queue_status: Dict[str, int]
    uptime: float
