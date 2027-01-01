"""WenDao v2.0 Digest Rules & Runs API (/api/v1/digests)."""

from __future__ import annotations

import logging
from typing import List, Optional
from uuid import UUID

from fastapi import APIRouter, Body, Depends, Query, Response, status
from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import api_error, require_api_key
from app.core.database import get_db, get_session_factory
from app.core.task_manager import task_manager
from app.models.v2 import DigestRule, DigestRun, Item
from app.schemas.v2 import (
    AsyncTaskResponse,
    DigestRuleCreateRequest,
    DigestRuleResponse,
    DigestRulesListResponse,
    DigestRuleUpdateRequest,
    DigestRunDetailResponse,
    DigestRunResponse,
    DigestRunsPageResponse,
    DigestTriggerRequest,
    FeedItemResponse,
)
from app.services.digest_service import (
    digest_rule_to_dict,
    digest_run_to_dict,
    digest_service,
)
from app.services.source_service import item_to_dict

logger = logging.getLogger(__name__)
router = APIRouter()


# ==================== Rules ====================

@router.get("/rules", response_model=DigestRulesListResponse)
async def list_digest_rules(
    category: Optional[str] = Query(default=None),
    enabled: Optional[bool] = Query(default=None),
    db: AsyncSession = Depends(get_db),
    _=Depends(require_api_key),
):
    stmt = select(DigestRule)
    if category:
        stmt = stmt.where(DigestRule.category == category)
    if enabled is not None:
        stmt = stmt.where(DigestRule.enabled.is_(enabled))
    stmt = stmt.order_by(DigestRule.created_at.asc())
    rows = (await db.execute(stmt)).scalars().all()
    return DigestRulesListResponse(
        total=len(rows),
        items=[DigestRuleResponse(**digest_rule_to_dict(r)) for r in rows],
    )


@router.post("/rules", response_model=DigestRuleResponse, status_code=status.HTTP_201_CREATED)
async def create_digest_rule(
    body: DigestRuleCreateRequest,
    db: AsyncSession = Depends(get_db),
    _=Depends(require_api_key),
):
    rule = DigestRule(
        name=body.name.strip(),
        category=body.category.value,
        cron_expression=body.cron_expression,
        notification_method=body.notification_method.value,
        webhook_url=body.webhook_url,
        ai_style=body.ai_style,
        profile=body.profile,
        enable_scoring=body.enable_scoring,
        score_threshold=body.score_threshold,
        max_items=body.max_items,
        default_source_limit=body.default_source_limit,
        topic_dedup=body.topic_dedup,
        enable_enrichment=body.enable_enrichment,
        enrich_top_n=body.enrich_top_n,
        scoring_rubric=body.scoring_rubric,
        enabled=body.enabled,
    )
    db.add(rule)
    await db.commit()
    await db.refresh(rule)
    return DigestRuleResponse(**digest_rule_to_dict(rule))


@router.get("/rules/{rule_id}", response_model=DigestRuleResponse)
async def get_digest_rule(
    rule_id: UUID,
    db: AsyncSession = Depends(get_db),
    _=Depends(require_api_key),
):
    rule = await db.get(DigestRule, rule_id)
    if rule is None:
        raise api_error(status.HTTP_404_NOT_FOUND, code="DIGEST_RULE_NOT_FOUND", detail="推送规则不存在")
    return DigestRuleResponse(**digest_rule_to_dict(rule))


@router.put("/rules/{rule_id}", response_model=DigestRuleResponse)
async def update_digest_rule(
    rule_id: UUID,
    body: DigestRuleUpdateRequest,
    db: AsyncSession = Depends(get_db),
    _=Depends(require_api_key),
):
    rule = await db.get(DigestRule, rule_id)
    if rule is None:
        raise api_error(status.HTTP_404_NOT_FOUND, code="DIGEST_RULE_NOT_FOUND", detail="推送规则不存在")

    data = body.model_dump(exclude_unset=True)
    for key, val in data.items():
        if key in ("category", "notification_method") and val is not None:
            val = val.value if hasattr(val, "value") else val
        if key == "name" and val is not None:
            val = val.strip()
        setattr(rule, key, val)

    await db.commit()
    await db.refresh(rule)
    return DigestRuleResponse(**digest_rule_to_dict(rule))


@router.delete("/rules/{rule_id}")
async def delete_digest_rule(
    rule_id: UUID,
    db: AsyncSession = Depends(get_db),
    _=Depends(require_api_key),
):
    rule = await db.get(DigestRule, rule_id)
    if rule is None:
        raise api_error(status.HTTP_404_NOT_FOUND, code="DIGEST_RULE_NOT_FOUND", detail="推送规则不存在")
    await db.delete(rule)
    await db.commit()
    return {"deleted": True, "id": str(rule_id)}


@router.post("/rules/{rule_id}/trigger")
async def trigger_digest_rule(
    rule_id: UUID,
    response: Response,
    body: Optional[DigestTriggerRequest] = Body(default=None),
    db: AsyncSession = Depends(get_db),
    _=Depends(require_api_key),
):
    rule = await db.get(DigestRule, rule_id)
    if rule is None:
        raise api_error(status.HTTP_404_NOT_FOUND, code="DIGEST_RULE_NOT_FOUND", detail="推送规则不存在")
    fetch_first = body.fetch_first if body is not None else True
    async_mode = body.async_mode if body is not None else True

    if async_mode:
        rule_name = rule.name
        rule_uuid = rule.id

        async def _run_digest() -> dict:
            factory = get_session_factory()
            async with factory() as bg_db:
                bg_rule = await bg_db.get(DigestRule, rule_uuid)
                if bg_rule is None:
                    raise RuntimeError("推送规则已被删除")
                run = await digest_service.execute_rule(bg_db, bg_rule, fetch_first=fetch_first)
                return digest_run_to_dict(run)

        snap = await task_manager.submit(
            kind="digest_trigger",
            target_id=str(rule_uuid),
            target_name=rule_name,
            dedup_key=f"digest_rule:{rule_uuid}",
            runner=_run_digest,
        )
        response.status_code = status.HTTP_202_ACCEPTED
        return AsyncTaskResponse(**snap)

    try:
        run = await digest_service.execute_rule(db, rule, fetch_first=fetch_first)
        return DigestRunResponse(**digest_run_to_dict(run))
    except Exception as exc:
        logger.error(f"触发推送规则失败 ({rule_id}): {exc}")
        raise api_error(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            code="DIGEST_RUN_FAILED",
            detail=f"执行推送规则失败: {exc}",
        )


# ==================== Runs (History) ====================

@router.get("/runs", response_model=DigestRunsPageResponse)
async def list_digest_runs(
    category: Optional[str] = Query(default=None),
    rule_id: Optional[UUID] = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    _=Depends(require_api_key),
):
    stmt = select(DigestRun)
    count_stmt = select(func.count(DigestRun.id))
    if category:
        stmt = stmt.where(DigestRun.category == category)
        count_stmt = count_stmt.where(DigestRun.category == category)
    if rule_id:
        stmt = stmt.where(DigestRun.rule_id == rule_id)
        count_stmt = count_stmt.where(DigestRun.rule_id == rule_id)

    total = int((await db.execute(count_stmt)).scalar() or 0)
    rows = (
        await db.execute(
            stmt.order_by(desc(DigestRun.created_at))
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).scalars().all()

    return DigestRunsPageResponse(
        total=total,
        page=page,
        page_size=page_size,
        items=[DigestRunResponse(**digest_run_to_dict(r)) for r in rows],
    )


async def _hydrate_items(db: AsyncSession, id_strings: List[str]) -> List[FeedItemResponse]:
    uuids: List[UUID] = []
    for s in id_strings:
        try:
            uuids.append(UUID(str(s)))
        except ValueError:
            continue
    if not uuids:
        return []
    rows = (await db.execute(select(Item).where(Item.id.in_(uuids)))).scalars().all()
    by_id = {str(it.id): it for it in rows}
    ordered: List[FeedItemResponse] = []
    for s in id_strings:
        it = by_id.get(str(s))
        if it is not None:
            ordered.append(FeedItemResponse(**item_to_dict(it, include_detail=False)))
    return ordered


@router.get("/runs/{run_id}", response_model=DigestRunDetailResponse)
async def get_digest_run_detail(
    run_id: UUID,
    db: AsyncSession = Depends(get_db),
    _=Depends(require_api_key),
):
    run = await db.get(DigestRun, run_id)
    if run is None:
        raise api_error(status.HTTP_404_NOT_FOUND, code="DIGEST_RUN_NOT_FOUND", detail="推送历史记录不存在")

    base = digest_run_to_dict(run)
    items = await _hydrate_items(db, base["item_ids"])
    passed_items = await _hydrate_items(db, base["passed_item_ids"])
    return DigestRunDetailResponse(**base, items=items, passed_items=passed_items)
