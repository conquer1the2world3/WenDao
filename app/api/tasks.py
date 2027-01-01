"""WenDao v2.0 Async Background Tasks API (/api/v1/tasks)."""

from __future__ import annotations

from typing import List, Optional

from fastapi import APIRouter, Depends, Query, status

from app.api.auth import api_error, require_api_key
from app.core.task_manager import task_manager
from app.schemas.v2 import AsyncTaskResponse, AsyncTasksListResponse

router = APIRouter()


@router.get("/", response_model=AsyncTasksListResponse)
@router.get("", response_model=AsyncTasksListResponse, include_in_schema=False)
async def list_async_tasks(
    status_filter: Optional[str] = Query(default=None, alias="status"),
    kind: Optional[str] = Query(default=None),
    ids: Optional[str] = Query(default=None, description="Comma-separated task IDs for batch polling"),
    limit: int = Query(default=30, ge=1, le=100),
    _=Depends(require_api_key),
):
    """List running/recent async tasks, or batch-query specific task IDs."""
    parsed_ids: Optional[List[str]] = None
    if ids is not None:
        parsed_ids = [s.strip() for s in ids.split(",") if s.strip()]

    rows = await task_manager.list_tasks(
        status=status_filter,
        kind=kind,
        task_ids=parsed_ids,
        limit=limit,
    )
    return AsyncTasksListResponse(
        total=len(rows),
        items=[AsyncTaskResponse(**r) for r in rows],
    )


@router.get("/{task_id}", response_model=AsyncTaskResponse)
async def get_async_task(
    task_id: str,
    _=Depends(require_api_key),
):
    """Get a single async task status and result."""
    snap = await task_manager.get_task(task_id)
    if snap is None:
        raise api_error(status.HTTP_404_NOT_FOUND, code="TASK_NOT_FOUND", detail="异步任务不存在或已过期")
    return AsyncTaskResponse(**snap)
