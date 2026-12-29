"""WenDao v2.0 SQLAlchemy ORM models (PostgreSQL + pgvector + pg_trgm)."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.config import settings
from app.core.database import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class ContentCategory(str, Enum):
    NEWS = "news"
    ARTICLE = "article"
    PODCAST = "podcast"
    MEDIA = "media"
    WEATHER = "weather"
    STOCK = "stock"
    REMINDER = "reminder"
    CUSTOM = "custom"


class ProviderType(str, Enum):
    FOLO = "folo"
    LINGOWHALE = "lingowhale"
    ZHIHU = "zhihu"
    RSS = "rss"
    WEATHER = "weather"
    STOCK = "stock"
    REMINDER = "reminder"
    CUSTOM = "custom"


class ItemStatus(str, Enum):
    NEW = "new"
    PUSHED = "pushed"
    PASSED = "passed"
    ARCHIVED = "archived"


class NotificationMethod(str, Enum):
    TELEGRAM = "telegram"
    WEBHOOK = "webhook"
    EMAIL = "email"


def infer_default_category(provider: str, fetch_config: Optional[Dict[str, Any]] = None) -> str:
    """Infer default ContentCategory from provider + fetch_config per API_V2_SPEC 4.2."""
    p = (provider or "").strip().lower()
    cfg = fetch_config or {}
    if p == ProviderType.FOLO.value:
        view = str(cfg.get("folo_view") or "articles").strip().lower()
        if view in ("articles", "article", "0"):
            return ContentCategory.ARTICLE.value
        if view in ("audios", "audio", "podcast", "podcasts", "4"):
            return ContentCategory.PODCAST.value
        if view in ("videos", "video", "pictures", "picture", "2", "3"):
            return ContentCategory.MEDIA.value
        return ContentCategory.NEWS.value
    if p in (ProviderType.LINGOWHALE.value, ProviderType.ZHIHU.value, ProviderType.RSS.value):
        return ContentCategory.NEWS.value
    if p == ProviderType.WEATHER.value:
        return ContentCategory.WEATHER.value
    if p == ProviderType.STOCK.value:
        return ContentCategory.STOCK.value
    if p == ProviderType.REMINDER.value:
        return ContentCategory.REMINDER.value
    return ContentCategory.CUSTOM.value


class Source(Base):
    __tablename__ = "sources"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    provider: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    category: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    fetch_config: Mapped[Dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    fetch_cron: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)

    last_fetched_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    last_status: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    last_fetched_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow
    )

    item_links: Mapped[List["ItemSource"]] = relationship(
        "ItemSource", back_populates="source", passive_deletes=True
    )


class Item(Base):
    __tablename__ = "items"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    category: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    canonical_url: Mapped[str] = mapped_column(String(2048), nullable=False, unique=True)
    url: Mapped[str] = mapped_column(String(2048), nullable=False, default="")
    fallback_url: Mapped[Optional[str]] = mapped_column(String(2048), nullable=True)
    title: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    content: Mapped[str] = mapped_column(Text, nullable=False, default="")
    content_html: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    author: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    cover_image: Mapped[Optional[str]] = mapped_column(String(2048), nullable=True)
    images: Mapped[List[str]] = mapped_column(JSONB, nullable=False, default=list)
    viewpoints: Mapped[List[str]] = mapped_column(JSONB, nullable=False, default=list)
    audio_meta: Mapped[Optional[Dict[str, Any]]] = mapped_column(JSONB, nullable=True)

    ai_score: Mapped[Optional[float]] = mapped_column(Float, nullable=True, index=True)
    ai_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    ai_tags: Mapped[List[str]] = mapped_column(JSONB, nullable=False, default=list)
    enriched_blocks: Mapped[List[Dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)
    embedding: Mapped[Optional[List[float]]] = mapped_column(Vector(settings.EMBEDDING_DIM), nullable=True)

    status: Mapped[str] = mapped_column(String(32), nullable=False, default=ItemStatus.NEW.value, index=True)
    is_read: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)
    is_starred: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)

    published_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow, index=True)
    pushed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    extra_meta: Mapped[Dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)

    source_links: Mapped[List["ItemSource"]] = relationship(
        "ItemSource", back_populates="item", cascade="all, delete-orphan", lazy="selectin"
    )

    __table_args__ = (
        Index("ix_items_cat_status_fetched", "category", "status", "fetched_at"),
    )


class ItemSource(Base):
    __tablename__ = "item_sources"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    item_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("items.id", ondelete="CASCADE"), nullable=False, index=True
    )
    source_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sources.id", ondelete="SET NULL"), nullable=True, index=True
    )
    source_name: Mapped[str] = mapped_column(String(200), nullable=False)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    external_id: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)

    item: Mapped["Item"] = relationship("Item", back_populates="source_links")
    source: Mapped[Optional["Source"]] = relationship("Source", back_populates="item_links")

    __table_args__ = (
        UniqueConstraint("item_id", "source_id", name="uq_item_sources_item_source"),
    )


class DigestRule(Base):
    __tablename__ = "digest_rules"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    category: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    cron_expression: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    notification_method: Mapped[str] = mapped_column(
        String(32), nullable=False, default=NotificationMethod.TELEGRAM.value
    )
    webhook_url: Mapped[Optional[str]] = mapped_column(String(2048), nullable=True)
    ai_style: Mapped[str] = mapped_column(String(32), nullable=False, default="normal")
    profile: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)

    enable_scoring: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    score_threshold: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    max_items: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    default_source_limit: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    topic_dedup: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    enable_enrichment: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    enrich_top_n: Mapped[int] = mapped_column(Integer, nullable=False, default=5)
    scoring_rubric: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)

    last_run_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow
    )

    runs: Mapped[List["DigestRun"]] = relationship("DigestRun", back_populates="rule")


class DigestRun(Base):
    __tablename__ = "digest_runs"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    rule_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("digest_rules.id", ondelete="SET NULL"), nullable=True, index=True
    )
    category: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    ai_summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    telegraph_url: Mapped[Optional[str]] = mapped_column(String(2048), nullable=True)
    item_ids: Mapped[List[str]] = mapped_column(JSONB, nullable=False, default=list)
    passed_item_ids: Mapped[List[str]] = mapped_column(JSONB, nullable=False, default=list)
    source_stats: Mapped[Dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow, index=True)

    rule: Mapped[Optional["DigestRule"]] = relationship("DigestRule", back_populates="runs")
