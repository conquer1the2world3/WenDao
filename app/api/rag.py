"""WenDao v2.0 Item-level Hybrid RAG API (/api/v1/rag)."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import api_error, require_api_key
from app.core.database import get_db
from app.schemas.v2 import RAGv2QueryRequest, RAGv2QueryResponse, RAGv2StatsResponse
from app.services.rag_service import rag_service

logger = logging.getLogger(__name__)
router = APIRouter()


@router.post("/query", response_model=RAGv2QueryResponse)
async def rag_query(
    request: RAGv2QueryRequest,
    db: AsyncSession = Depends(get_db),
    _=Depends(require_api_key),
):
    """Semantic + pg_trgm hybrid Q&A over PostgreSQL Item pool."""
    try:
        res = await rag_service.query_v2(
            db,
            query=request.query,
            category=request.category.value if request.category else None,
            days=request.days,
            top_k=request.top_k,
        )
        return RAGv2QueryResponse(**res)
    except Exception as exc:
        logger.error(f"RAG v2 查询失败: {exc}")
        raise api_error(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            code="RAG_QUERY_FAILED",
            detail=f"RAG 查询失败: {exc}",
        )


@router.get("/stats", response_model=RAGv2StatsResponse)
async def rag_stats(
    db: AsyncSession = Depends(get_db),
    _=Depends(require_api_key),
):
    """Return pgvector indexing statistics."""
    stats = await rag_service.get_stats(db)
    return RAGv2StatsResponse(**stats)


@router.post("/backfill")
async def rag_backfill(
    limit: int = 50,
    _=Depends(require_api_key),
):
    """Backfill embeddings for recent unindexed Items."""
    indexed = await rag_service.backfill_missing_embeddings(limit=max(1, min(limit, 500)))
    return {"success": True, "indexed": indexed}
