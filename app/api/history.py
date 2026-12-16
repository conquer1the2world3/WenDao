from fastapi import APIRouter, Depends, HTTPException, Query, status
import logging

from app.api.auth import require_api_key
from app.core.redis_client import redis_client
from app.schemas.history import HistoryItem, HistoryListResponse

logger = logging.getLogger(__name__)
router = APIRouter()


@router.get("/", response_model=HistoryListResponse)
async def list_history(
    page: int = Query(1, ge=1, description="页码"),
    page_size: int = Query(20, ge=1, le=100, description="每页大小"),
    subscription_id: str = Query("", description="按订阅ID筛选"),
    source: str = Query("", description="按来源筛选"),
    _=Depends(require_api_key),
):
    try:
        if subscription_id:
            ids = await redis_client.get_history_ids(subscription_id=subscription_id)
        else:
            ids = await redis_client.get_history_ids()

        # 过滤source
        if source:
            filtered = []
            for hid in ids:
                raw = await redis_client.get_history_item(hid)
                if raw and raw.get("source") == source:
                    filtered.append(hid)
            ids = filtered

        total = len(ids)
        start = (page - 1) * page_size
        end = start + page_size

        items = []
        for hid in ids[start:end]:
            raw = await redis_client.get_history_item(hid)
            if raw:
                items.append(HistoryItem(**raw))

        return HistoryListResponse(
            total=total, page=page, page_size=page_size, items=items
        )

    except Exception as e:
        logger.error(f"获取历史记录失败: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"获取历史记录失败: {str(e)}",
        )


@router.get("/{history_id}", response_model=HistoryItem)
async def get_history(history_id: str, _=Depends(require_api_key)):
    raw = await redis_client.get_history_item(history_id)
    if not raw:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="历史记录不存在",
        )
    return HistoryItem(**raw)
