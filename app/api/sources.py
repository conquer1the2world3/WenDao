"""WenDao v2.0 Sources API (/api/v1/sources)."""

from __future__ import annotations

import logging
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import api_error, require_api_key
from app.core.database import get_db
from app.models.v2 import Item, ItemSource, Source, infer_default_category
from app.schemas.v2 import (
    SourceCreateRequest,
    SourceFetchResponse,
    SourceFromPresetRequest,
    SourceResponse,
    SourcesListResponse,
    SourceUpdateRequest,
)
from app.services.presets import get_preset, list_presets, match_presets
from app.services.source_service import fetch_and_ingest_source, source_to_dict

logger = logging.getLogger(__name__)
router = APIRouter()


@router.get("/presets")
async def get_source_presets(
    q: Optional[str] = Query(default=None),
    category: Optional[str] = Query(default=None),
    _=Depends(require_api_key),
):
    """Browse or search curated v2 source presets."""
    items = match_presets(q, limit=20) if (q and q.strip()) else list_presets()
    if category:
        items = [p for p in items if p["category"] == category]
    return {"total": len(items), "items": items}


@router.post("/from-preset", response_model=SourceResponse, status_code=status.HTTP_201_CREATED)
async def create_source_from_preset(
    body: SourceFromPresetRequest,
    db: AsyncSession = Depends(get_db),
    _=Depends(require_api_key),
):
    """Create a Source from a built-in curated preset."""
    preset = get_preset(body.preset_id)
    if not preset:
        raise api_error(status.HTTP_404_NOT_FOUND, code="PRESET_NOT_FOUND", detail="预设信息源不存在")

    cfg = dict(preset["fetch_config"])
    if body.fetch_config_overrides:
        cfg.update(body.fetch_config_overrides)

    src = Source(
        name=(body.name or preset["name"]).strip()[:200],
        provider=preset["provider"],
        category=body.category.value if body.category else preset["category"],
        fetch_config=cfg,
        fetch_cron=body.fetch_cron if body.fetch_cron is not None else preset["fetch_cron"],
        enabled=True,
    )
    db.add(src)
    await db.commit()
    await db.refresh(src)
    return SourceResponse(**source_to_dict(src))


@router.get("/", response_model=SourcesListResponse)
@router.get("", response_model=SourcesListResponse, include_in_schema=False)
async def list_sources(
    category: Optional[str] = Query(default=None),
    provider: Optional[str] = Query(default=None),
    enabled: Optional[bool] = Query(default=None),
    db: AsyncSession = Depends(get_db),
    _=Depends(require_api_key),
):
    stmt = select(Source)
    if category:
        stmt = stmt.where(Source.category == category)
    if provider:
        stmt = stmt.where(Source.provider == provider)
    if enabled is not None:
        stmt = stmt.where(Source.enabled.is_(enabled))
    stmt = stmt.order_by(Source.created_at.desc())
    rows = (await db.execute(stmt)).scalars().all()
    return SourcesListResponse(
        total=len(rows),
        items=[SourceResponse(**source_to_dict(r)) for r in rows],
    )


@router.post("/", response_model=SourceResponse, status_code=status.HTTP_201_CREATED)
@router.post("", response_model=SourceResponse, status_code=status.HTTP_201_CREATED, include_in_schema=False)
async def create_source(
    body: SourceCreateRequest,
    db: AsyncSession = Depends(get_db),
    _=Depends(require_api_key),
):
    resolved_category = (
        body.category.value
        if body.category is not None
        else infer_default_category(body.provider.value, body.fetch_config)
    )
    src = Source(
        name=body.name.strip(),
        provider=body.provider.value,
        category=resolved_category,
        fetch_config=dict(body.fetch_config or {}),
        fetch_cron=body.fetch_cron,
        enabled=body.enabled,
    )
    db.add(src)
    await db.commit()
    await db.refresh(src)
    return SourceResponse(**source_to_dict(src))


@router.get("/{source_id}", response_model=SourceResponse)
async def get_source(
    source_id: UUID,
    db: AsyncSession = Depends(get_db),
    _=Depends(require_api_key),
):
    src = await db.get(Source, source_id)
    if src is None:
        raise api_error(status.HTTP_404_NOT_FOUND, code="SOURCE_NOT_FOUND", detail="信息源不存在")
    return SourceResponse(**source_to_dict(src))


@router.put("/{source_id}", response_model=SourceResponse)
async def update_source(
    source_id: UUID,
    body: SourceUpdateRequest,
    db: AsyncSession = Depends(get_db),
    _=Depends(require_api_key),
):
    src = await db.get(Source, source_id)
    if src is None:
        raise api_error(status.HTTP_404_NOT_FOUND, code="SOURCE_NOT_FOUND", detail="信息源不存在")

    if body.name is not None:
        src.name = body.name.strip()
    if body.provider is not None:
        src.provider = body.provider.value
    if body.category is not None:
        src.category = body.category.value
    if body.fetch_config is not None:
        src.fetch_config = dict(body.fetch_config)
    if body.fetch_cron is not None:
        src.fetch_cron = body.fetch_cron or None
    if body.enabled is not None:
        src.enabled = body.enabled

    await db.commit()
    await db.refresh(src)
    return SourceResponse(**source_to_dict(src))


@router.delete("/{source_id}")
async def delete_source(
    source_id: UUID,
    delete_items: bool = Query(default=False),
    db: AsyncSession = Depends(get_db),
    _=Depends(require_api_key),
):
    src = await db.get(Source, source_id)
    if src is None:
        raise api_error(status.HTTP_404_NOT_FOUND, code="SOURCE_NOT_FOUND", detail="信息源不存在")

    deleted_items_count = 0
    if delete_items:
        exclusive_ids_subq = (
            select(ItemSource.item_id)
            .group_by(ItemSource.item_id)
            .having(func.count(ItemSource.id) == 1)
            .where(ItemSource.item_id.in_(select(ItemSource.item_id).where(ItemSource.source_id == source_id)))
        )
        res = await db.execute(delete(Item).where(Item.id.in_(exclusive_ids_subq)))
        deleted_items_count = int(res.rowcount or 0)

    await db.delete(src)
    await db.commit()
    return {"deleted": True, "id": str(source_id), "deleted_items": deleted_items_count}


@router.post("/{source_id}/fetch", response_model=SourceFetchResponse)
async def fetch_source_now(
    source_id: UUID,
    db: AsyncSession = Depends(get_db),
    _=Depends(require_api_key),
):
    src = await db.get(Source, source_id)
    if src is None:
        raise api_error(status.HTTP_404_NOT_FOUND, code="SOURCE_NOT_FOUND", detail="信息源不存在")
    try:
        res = await fetch_and_ingest_source(db, src)
        return SourceFetchResponse(**res)
    except Exception as exc:
        raise api_error(
            status.HTTP_502_BAD_GATEWAY,
            code="SOURCE_FETCH_FAILED",
            detail=f"抓取失败: {exc}",
        )
