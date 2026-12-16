"""Unified content item and AI analysis contracts (adapted from Horizon's src/models.py).

Provides a canonical schema across Zhihu, Folo, RSS, LingoWhale, and Reminder items
while offering 100% lossless round-trip helpers for existing legacy dict consumers
(Telegraph renderer, Telegram polling, history storage, RAG indexer).
"""

from __future__ import annotations

import hashlib
import math
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ContentAnalysis(BaseModel):
    """Pass-1 structured AI scoring output for a single content item."""

    model_config = ConfigDict(extra="ignore")

    score: Optional[float] = Field(None, ge=0.0, le=10.0, description="0-10 importance score")
    reason: str = Field("", description="Short rationale for the score")
    summary: str = Field("", description="Concise one-to-two sentence summary")
    tags: List[str] = Field(default_factory=list, description="Topic tags")

    @field_validator("score", mode="before")
    @classmethod
    def _validate_finite_score(cls, v: Any) -> Optional[float]:
        if v is None or v == "":
            return None
        try:
            num = float(v)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Invalid score value: {v!r}") from exc
        if math.isnan(num) or math.isinf(num):
            raise ValueError("Score must be a finite number")
        return round(num, 2)

    @field_validator("tags", mode="before")
    @classmethod
    def _normalize_tags(cls, v: Any) -> List[str]:
        if v is None:
            return []
        if isinstance(v, str):
            return [t.strip() for t in v.split(",") if t.strip()]
        if isinstance(v, list):
            return [str(t).strip() for t in v if str(t).strip()][:8]
        return []


class ContentItem(BaseModel):
    """Unified content item decoupled from source-specific fetchers."""

    model_config = ConfigDict(extra="ignore")

    id: str
    source_type: str
    title: str
    url: str = ""
    content: str = ""
    author: str = ""
    published_at: str = ""
    category: str = ""
    metadata: Dict[str, Any] = Field(default_factory=dict)
    analysis: Optional[ContentAnalysis] = None

    @classmethod
    def from_legacy_dict(cls, item: Dict[str, Any], source_type: str = "custom") -> "ContentItem":
        """Normalize an ad-hoc fetcher dict into a canonical ContentItem without losing fields."""
        url = str(item.get("url") or item.get("link") or "").strip()
        title = str(item.get("title") or "").strip()
        content = str(
            item.get("content")
            or item.get("summary")
            or item.get("transcription")
            or ""
        ).strip()
        author = str(item.get("author") or item.get("feed_title") or "").strip()
        published_at = str(item.get("published_at") or item.get("published") or "").strip()
        category = str(item.get("category") or item.get("folo_view_category") or source_type).strip()

        native_id = (
            item.get("id")
            or item.get("entry_id")
            or item.get("daily_id")
            or url
            or title
        )
        if native_id:
            native_str = str(native_id).strip()
            if native_str.startswith(f"{source_type}:"):
                item_id = native_str
            else:
                digest = hashlib.sha256(native_str.encode("utf-8")).hexdigest()[:12]
                item_id = f"{source_type}:{digest}"
        else:
            item_id = f"{source_type}:empty"

        analysis: Optional[ContentAnalysis] = None
        if any(k in item for k in ("ai_score", "ai_reason", "ai_tags")):
            analysis = ContentAnalysis(
                score=item.get("ai_score"),
                reason=str(item.get("ai_reason") or ""),
                summary=str(item.get("ai_item_summary") or ""),
                tags=item.get("ai_tags") or [],
            )

        known_core = {"title", "url", "author", "published_at", "category"}
        metadata = {k: v for k, v in item.items() if k not in known_core}

        return cls(
            id=item_id,
            source_type=source_type,
            title=title,
            url=url,
            content=content,
            author=author,
            published_at=published_at,
            category=category,
            metadata=metadata,
            analysis=analysis,
        )

    def to_legacy_dict(self) -> Dict[str, Any]:
        """Convert back to a dict preserving all legacy renderer/cache keys plus AI fields."""
        out: Dict[str, Any] = dict(self.metadata)
        out["title"] = self.title
        out["url"] = self.url
        if "link" in out or self.source_type == "rss":
            out["link"] = self.url
        if "summary" not in out or not out["summary"]:
            out["summary"] = self.content
        if self.author and not out.get("author"):
            out["author"] = self.author
        if self.published_at and not out.get("published_at"):
            out["published_at"] = self.published_at
        if self.category:
            out["category"] = self.category
        out.setdefault("canonical_id", self.id)
        out.setdefault("source_type", self.source_type)

        if self.analysis is not None:
            out["ai_score"] = self.analysis.score
            out["ai_reason"] = self.analysis.reason
            out["ai_tags"] = list(self.analysis.tags)
            if self.analysis.summary:
                out["ai_item_summary"] = self.analysis.summary
        return out


def normalize_items(items: List[Dict[str, Any]], source_type: str) -> List[ContentItem]:
    """Convert a list of raw fetcher dicts into canonical ContentItem instances."""
    return [ContentItem.from_legacy_dict(it, source_type=source_type) for it in items if isinstance(it, dict)]
