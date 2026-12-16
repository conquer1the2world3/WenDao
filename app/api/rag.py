from fastapi import APIRouter, Depends, HTTPException, status
import logging

from app.api.auth import require_api_key
from app.schemas.rag import RAGQueryRequest, RAGQueryResponse
from app.services.rag_service import rag_service

logger = logging.getLogger(__name__)
router = APIRouter()


@router.post("/query", response_model=RAGQueryResponse)
async def rag_query(request: RAGQueryRequest, _=Depends(require_api_key)):
    """RAG查询：用自然语言搜索历史推送内容"""
    try:
        result = await rag_service.query(
            question=request.question,
            top_k=request.top_k,
            score_threshold=request.score_threshold,
        )
        return RAGQueryResponse(
            answer=result["answer"],
            sources=result["sources"],
            tokens_used=result["tokens_used"],
        )
    except Exception as e:
        logger.error(f"RAG查询失败: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"RAG查询失败: {str(e)}",
        )


@router.post("/rebuild", response_model=dict)
async def rag_rebuild(_=Depends(require_api_key)):
    """手动重建RAG索引"""
    try:
        await rag_service.initialize()
        return {"success": True, "count": len(rag_service.embeddings)}
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"重建索引失败: {str(e)}",
        )


@router.get("/status", response_model=dict)
async def rag_status(_=Depends(require_api_key)):
    """查看RAG索引状态"""
    return {
        "initialized": rag_service.initialized,
        "index_size": len(rag_service.embeddings),
    }
