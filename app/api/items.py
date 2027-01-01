"""WenDao v2.0 Feed Items API (/api/v1/items)."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, status
from fastapi.responses import StreamingResponse
import httpx
from sqlalchemy import and_, case, desc, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import api_error, require_api_key
from app.core.config import settings
from app.core.database import get_db
from app.core.url_security import (
    DEFAULT_MAX_REDIRECTS,
    UnsafeURLError,
    get_allowed_private_hosts,
    is_redirect_status,
    resolve_redirect_url,
    validate_public_http_url,
)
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


def _public_base_url(request: Request) -> str:
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme or "http"
    proto = proto.split(",")[0].strip()
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc
    host = host.split(",")[0].strip()
    return f"{proto}://{host}" if host else ""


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
    request: Request,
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

    base_url = _public_base_url(request)
    return ItemsPageResponse(
        total=total,
        page=page,
        page_size=page_size,
        items=[FeedItemResponse(**item_to_dict(it, include_detail=False, public_base_url=base_url)) for it in rows],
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


@router.api_route("/{item_id}/audio", methods=["GET", "HEAD"])
async def stream_item_audio(
    item_id: UUID,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Stream podcast audio through backend proxy with Range support (avoids HTTPS Mixed Content & geo-blocks)."""
    item = await db.get(Item, item_id)
    if item is None:
        raise api_error(status.HTTP_404_NOT_FOUND, code="ITEM_NOT_FOUND", detail="内容条目不存在")
    am = item.audio_meta if isinstance(item.audio_meta, dict) else {}
    raw_url = str(am.get("source_audio_url") or am.get("audio_url") or "").strip()
    if not raw_url or not raw_url.startswith(("http://", "https://")):
        raise api_error(status.HTTP_404_NOT_FOUND, code="AUDIO_NOT_FOUND", detail="该条目无音频地址")

    allowed_hosts = get_allowed_private_hosts(settings)
    use_proxy = bool(settings.PROXY_URL)
    proxies = {"http://": settings.PROXY_URL, "https://": settings.PROXY_URL} if settings.PROXY_URL else None
    req_headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    }
    range_header = request.headers.get("range")
    if range_header:
        req_headers["Range"] = range_header

    client = httpx.AsyncClient(proxies=proxies, timeout=httpx.Timeout(30.0, read=120.0))
    try:
        current_url = raw_url
        upstream_resp = None
        for hop in range(DEFAULT_MAX_REDIRECTS + 1):
            await validate_public_http_url(
                current_url, allow_private_hosts=allowed_hosts, via_proxy=use_proxy
            )
            req = client.build_request("GET", current_url, headers=req_headers)
            resp = await client.send(req, stream=True)
            loc = resp.headers.get("location") or resp.headers.get("Location")
            if is_redirect_status(resp.status_code) and loc:
                await resp.aclose()
                if hop == DEFAULT_MAX_REDIRECTS:
                    await client.aclose()
                    raise api_error(status.HTTP_502_BAD_GATEWAY, code="AUDIO_REDIRECT_LIMIT", detail="音频重定向次数过多")
                current_url = resolve_redirect_url(current_url, loc)
                continue
            upstream_resp = resp
            break

        if upstream_resp is None or upstream_resp.status_code not in (200, 206):
            code = upstream_resp.status_code if upstream_resp is not None else 502
            if upstream_resp is not None:
                await upstream_resp.aclose()
            await client.aclose()
            raise api_error(status.HTTP_502_BAD_GATEWAY, code="AUDIO_UPSTREAM_ERROR", detail=f"上游音频返回 HTTP {code}")

        resp_headers = {
            "Accept-Ranges": "bytes",
            "Cache-Control": "public, max-age=3600",
        }
        for h in ("content-length", "content-range", "etag", "last-modified"):
            v = upstream_resp.headers.get(h)
            if v:
                resp_headers[h.title()] = v
        media_type = upstream_resp.headers.get("content-type") or "audio/mpeg"

        async def _iter_chunks():
            try:
                async for chunk in upstream_resp.aiter_bytes(65536):
                    yield chunk
            finally:
                await upstream_resp.aclose()
                await client.aclose()

        return StreamingResponse(
            _iter_chunks(),
            status_code=upstream_resp.status_code,
            media_type=media_type,
            headers=resp_headers,
        )
    except UnsafeURLError as exc:
        await client.aclose()
        raise api_error(status.HTTP_400_BAD_REQUEST, code="UNSAFE_AUDIO_URL", detail=str(exc))
    except Exception:
        await client.aclose()
        raise


@router.get("/{item_id}", response_model=FeedItemDetailResponse)
async def get_item_detail(
    item_id: UUID,
    request: Request,
    db: AsyncSession = Depends(get_db),
    _=Depends(require_api_key),
):
    """Get full item detail including content, HTML, enriched blocks, and full audio_meta."""
    item = await db.get(Item, item_id)
    if item is None:
        raise api_error(status.HTTP_404_NOT_FOUND, code="ITEM_NOT_FOUND", detail="内容条目不存在")
    return FeedItemDetailResponse(**item_to_dict(item, include_detail=True, public_base_url=_public_base_url(request)))


@router.patch("/{item_id}", response_model=FeedItemResponse)
async def patch_item(
    item_id: UUID,
    body: ItemPatchRequest,
    request: Request,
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

    return FeedItemResponse(**item_to_dict(item, include_detail=False, public_base_url=_public_base_url(request)))
