"""WenDao v2.0 Feed Items API (/api/v1/items)."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import and_, case, desc, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import api_error, require_api_key
from app.core.database import get_db
from app.models.v2 import ContentCategory, Item, ItemSource, ItemStatus, Source
from app.schemas.v2 import (
    BatchReadRequest,
    BatchReadResponse,
    CategoryStats,
    FeedItemDetailResponse,
    FeedItemResponse,
    ItemPatchRequest,
    ItemsPageResponse,
    ItemsStatsResponse,
)
from app.services.content_fetcher import mark_folo_read
from app.services.source_service import item_to_dict

logger = logging.getLogger(__name__)
router = APIRouter()


@router.get("/stats", response_model=ItemsStatsResponse)
async def get_items_stats(
    db: AsyncSession = Depends(get_db),
    _=Depends(require_api_key),
):
    """Global stats and per-category counts for sidebar badges and header pills."""
    now = datetime.now(timezone.utc)
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)

    active_sources = (
        await db.execute(select(func.count(Source.id)).where(Source.enabled.is_(True)))
    ).scalar() or 0

    agg_row = (
        await db.execute(
            select(
                func.count(Item.id).filter(
                    Item.status == ItemStatus.PUSHED.value,
                    or_(Item.pushed_at >= today_start, Item.fetched_at >= today_start),
                ).label("today_pushed"),
                func.count(Item.id).filter(Item.is_read.is_(False)).label("unread_total"),
                func.count(Item.id).filter(Item.is_read.is_(True)).label("read_total"),
                func.count(Item.id).filter(Item.is_starred.is_(True)).label("starred_total"),
            )
        )
    ).one()

    cat_rows = (
        await db.execute(
            select(
                Item.category,
                func.count(Item.id).label("total"),
                func.count(Item.id).filter(Item.is_read.is_(False)).label("unread"),
                func.count(Item.id).filter(
                    or_(Item.pushed_at >= today_start, Item.fetched_at >= today_start)
                ).label("today"),
            ).group_by(Item.category)
        )
    ).all()

    by_category = {
        cat.value: CategoryStats()
        for cat in (
            ContentCategory.NEWS,
            ContentCategory.ARTICLE,
            ContentCategory.PODCAST,
            ContentCategory.WEATHER,
            ContentCategory.REMINDER,
        )
    }
    for row in cat_rows:
        by_category[row.category] = CategoryStats(
            total=int(row.total or 0),
            unread=int(row.unread or 0),
            today=int(row.today or 0),
        )

    return ItemsStatsResponse(
        today_pushed=int(agg_row.today_pushed or 0),
        active_sources=int(active_sources),
        unread_total=int(agg_row.unread_total or 0),
        read_total=int(agg_row.read_total or 0),
        starred_total=int(agg_row.starred_total or 0),
        by_category=by_category,
    )


@router.get("/", response_model=ItemsPageResponse)
@router.get("", response_model=ItemsPageResponse, include_in_schema=False)
async def list_items(
    category: Optional[str] = Query(default=None),
    source_id: Optional[UUID] = Query(default=None),
    status_filter: Optional[str] = Query(default=None, alias="status"),
    is_read: Optional[bool] = Query(default=None),
    is_starred: Optional[bool] = Query(default=None),
    min_score: Optional[float] = Query(default=None),
    tag: Optional[str] = Query(default=None),
    q: Optional[str] = Query(default=None),
    date_from: Optional[datetime] = Query(default=None),
    date_to: Optional[datetime] = Query(default=None),
    sort: str = Query(default="published_desc", pattern="^(published_desc|fetched_desc|score_desc)$"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    _=Depends(require_api_key),
):
    """Paginated feed item query with pg_trgm keyword search and filters."""
    conditions = []
    if category:
        conditions.append(Item.category == category)
    if status_filter:
        conditions.append(Item.status == status_filter)
    if is_read is not None:
        conditions.append(Item.is_read.is_(is_read))
    if is_starred is not None:
        conditions.append(Item.is_starred.is_(is_starred))
    if min_score is not None:
        conditions.append(Item.ai_score >= min_score)
    if tag:
        conditions.append(Item.ai_tags.contains([tag]))
    if date_from is not None:
        conditions.append(func.coalesce(Item.published_at, Item.fetched_at) >= date_from)
    if date_to is not None:
        conditions.append(func.coalesce(Item.published_at, Item.fetched_at) <= date_to)
    if q and q.strip():
        kw = q.strip()
        like_pat = f"%{kw}%"
        conditions.append(
            or_(
                Item.title.ilike(like_pat),
                Item.summary.ilike(like_pat),
                Item.content.ilike(like_pat),
            )
        )

    base_stmt = select(Item)
    count_stmt = select(func.count(func.distinct(Item.id)))
    if source_id is not None:
        base_stmt = base_stmt.join(ItemSource, ItemSource.item_id == Item.id)
        count_stmt = count_stmt.join(ItemSource, ItemSource.item_id == Item.id)
        conditions.append(ItemSource.source_id == source_id)

    if conditions:
        where_clause = and_(*conditions)
        base_stmt = base_stmt.where(where_clause)
        count_stmt = count_stmt.where(where_clause)

    total = int((await db.execute(count_stmt)).scalar() or 0)

    if sort == "score_desc":
        order_cols = (
            case((Item.ai_score.is_(None), 1), else_=0),
            desc(Item.ai_score),
            desc(Item.fetched_at),
        )
    elif sort == "fetched_desc":
        order_cols = (desc(Item.fetched_at),)
    else:
        order_cols = (
            desc(func.coalesce(Item.published_at, Item.fetched_at)),
            desc(Item.fetched_at),
        )

    rows = (
        await db.execute(
            base_stmt.order_by(*order_cols)
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).scalars().unique().all()

    return ItemsPageResponse(
        total=total,
        page=page,
        page_size=page_size,
        items=[FeedItemResponse(**item_to_dict(it, include_detail=False)) for it in rows],
    )


@router.post("/batch-read", response_model=BatchReadResponse)
async def batch_mark_read(
    body: BatchReadRequest,
    db: AsyncSession = Depends(get_db),
    _=Depends(require_api_key),
):
    """Batch mark items as read/unread by item_ids or by category/before."""
    if not body.item_ids and not body.category and body.before is None:
        raise api_error(
            status.HTTP_400_BAD_REQUEST,
            code="INVALID_BATCH_FILTER",
            detail="必须提供 item_ids 或 category/before 筛选条件",
        )

    conditions = []
    if body.item_ids:
        conditions.append(Item.id.in_(body.item_ids))
    if body.category:
        conditions.append(Item.category == body.category.value)
    if body.before is not None:
        conditions.append(func.coalesce(Item.published_at, Item.fetched_at) <= body.before)

    stmt = update(Item).where(and_(*conditions)).values(is_read=body.is_read)
    res = await db.execute(stmt)
    await db.commit()
    return BatchReadResponse(updated=int(res.rowcount or 0))


@router.get("/{item_id}", response_model=FeedItemDetailResponse)
async def get_item_detail(
    item_id: UUID,
    db: AsyncSession = Depends(get_db),
    _=Depends(require_api_key),
):
    """Get full item detail including content, HTML, enriched blocks, and full audio_meta."""
    item = await db.get(Item, item_id)
    if item is None:
        raise api_error(status.HTTP_404_NOT_FOUND, code="ITEM_NOT_FOUND", detail="内容条目不存在")
    return FeedItemDetailResponse(**item_to_dict(item, include_detail=True))


@router.patch("/{item_id}", response_model=FeedItemResponse)
async def patch_item(
    item_id: UUID,
    body: ItemPatchRequest,
    db: AsyncSession = Depends(get_db),
    _=Depends(require_api_key),
):
    """Update is_read / is_starred / status of a single item."""
    item = await db.get(Item, item_id)
    if item is None:
        raise api_error(status.HTTP_404_NOT_FOUND, code="ITEM_NOT_FOUND", detail="内容条目不存在")

    prev_read = item.is_read
    if body.is_read is not None:
        item.is_read = body.is_read
    if body.is_starred is not None:
        item.is_starred = body.is_starred
    if body.status is not None:
        item.status = body.status.value

    await db.commit()
    await db.refresh(item)

    # Best-effort async Folo read sync when transitioning unread -> read
    if body.is_read is True and not prev_read:
        extra = item.extra_meta or {}
        folo_eid = extra.get("entry_id")
        if folo_eid and any(link.provider == "folo" for link in (item.source_links or [])):
            asyncio.ensure_future(
                mark_folo_read([str(folo_eid)], token=extra.get("folo_token") or None)
            )

    return FeedItemResponse(**item_to_dict(item, include_detail=False))
