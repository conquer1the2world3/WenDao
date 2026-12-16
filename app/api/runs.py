"""Read-only API for inspecting staged pipeline run artifacts (debug / replay)."""

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.api.auth import require_api_key
from app.core.run_store import STAGES, run_store

router = APIRouter()


@router.get("/", response_model=dict)
async def list_runs(
    limit: int = Query(20, ge=1, le=100, description="返回数量"),
    subscription_id: str = Query("", description="按订阅ID筛选"),
    _=Depends(require_api_key),
):
    runs = await run_store.list_runs(limit=limit, subscription_id=subscription_id)
    return {"total": len(runs), "items": runs}


@router.get("/{run_id}", response_model=dict)
async def get_run_meta(run_id: str, _=Depends(require_api_key)):
    try:
        meta = await run_store.get_meta(run_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    if not meta:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="运行记录不存在或已过期")
    return meta


@router.get("/{run_id}/stage/{stage}", response_model=dict)
async def get_run_stage(run_id: str, stage: str, _=Depends(require_api_key)):
    if stage not in STAGES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"无效阶段 '{stage}'，可选: {', '.join(STAGES)}",
        )
    try:
        data = await run_store.get_stage(run_id, stage)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    if data is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="该阶段快照不存在或已失效")
    return {"run_id": run_id, "stage": stage, "data": data}
