"""WenDao v2.0 Item-level Hybrid RAG Service (PostgreSQL pgvector + pg_trgm)."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import aiohttp
from sqlalchemy import func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_session_factory
from app.models.v2 import Item
from app.services.ai_service import AIService
from app.services.dedup_service import normalize_url

logger = logging.getLogger(__name__)

HYBRID_ALPHA = 0.7


class RAGService:
    """Item-level hybrid retrieval using PostgreSQL pgvector cosine similarity + pg_trgm."""

    def __init__(self):
        self.ai_service = AIService()

    def _prepare_item_text(self, item: Item) -> str:
        parts = []
        if item.title:
            parts.append(item.title.strip())
        if item.summary:
            parts.append(item.summary.strip()[:800])
        elif item.content:
            parts.append(item.content.strip()[:800])
        if item.ai_tags:
            parts.append(" ".join(str(t) for t in item.ai_tags[:8]))
        return "\n".join(parts).strip()

    async def _get_embedding(self, text_val: str, task: str = "query") -> Optional[List[float]]:
        """Call Ollama /api/embeddings to generate a vector."""
        if not text_val or not text_val.strip():
            return None
        try:
            base = settings.OPENAI_BASE_URL.rstrip("/")
            if base.endswith("/v1"):
                base = base[:-3]
            elif base.endswith("/v1/"):
                base = base[:-4]
            url = f"{base}/api/embeddings"
            prefix = "search_query: " if task == "query" else "search_document: "
            payload = {"model": settings.EMBEDDING_MODEL, "prompt": f"{prefix}{text_val[:4000]}"}
            async with aiohttp.ClientSession() as session:
                async with session.post(url, json=payload, timeout=60) as resp:
                    if resp.status != 200:
                        logger.warning(f"Embedding API returned {resp.status}")
                        return None
                    data = await resp.json()
                    emb = data.get("embedding")
                    if isinstance(emb, list) and len(emb) == settings.EMBEDDING_DIM:
                        return emb
                    if isinstance(emb, list):
                        logger.warning(
                            f"Embedding dim mismatch: got {len(emb)}, expected {settings.EMBEDDING_DIM}"
                        )
                    return None
        except asyncio.TimeoutError:
            logger.warning("Embedding API timeout")
            return None
        except Exception as exc:
            logger.warning(f"Embedding API error: {exc}")
            return None

    async def embed_item(self, item: Item) -> bool:
        """Compute and assign item.embedding in-place (caller commits)."""
        text_val = self._prepare_item_text(item)
        if not text_val:
            return False
        emb = await self._get_embedding(text_val, task="document")
        if emb is None:
            return False
        item.embedding = emb
        return True

    async def backfill_missing_embeddings(self, limit: int = 50) -> int:
        """Background task: embed recent items that do not yet have a vector."""
        factory = get_session_factory()
        indexed = 0
        try:
            async with factory() as session:
                rows = (
                    await session.execute(
                        select(Item)
                        .where(Item.embedding.is_(None))
                        .order_by(Item.fetched_at.desc())
                        .limit(limit)
                    )
                ).scalars().all()
                for item in rows:
                    if await self.embed_item(item):
                        indexed += 1
                if indexed:
                    await session.commit()
                    logger.info(f"RAG 后台补齐 {indexed} 条 Item 向量索引")
        except Exception as exc:
            logger.warning(f"RAG 后台向量补齐失败: {exc}")
        return indexed

    async def get_stats(self, session: AsyncSession) -> Dict[str, Any]:
        total_items = (await session.execute(select(func.count(Item.id)))).scalar() or 0
        indexed_items = (
            await session.execute(select(func.count(Item.id)).where(Item.embedding.is_not(None)))
        ).scalar() or 0
        return {
            "total_items": int(total_items),
            "indexed_items": int(indexed_items),
            "embedding_model": settings.EMBEDDING_MODEL,
            "embedding_dim": settings.EMBEDDING_DIM,
        }

    async def _hybrid_search_items(
        self,
        session: AsyncSession,
        query: str,
        *,
        category: Optional[str] = None,
        days: int = 14,
        top_k: int = 6,
        exclude_canonical_url: str = "",
        use_vector: bool = True,
    ) -> List[tuple[Item, float]]:
        cutoff = datetime.now(timezone.utc) - timedelta(days=max(1, min(int(days), 365)))
        q_emb = await self._get_embedding(query, task="query") if use_vector else None

        conditions = [
            or_(
                Item.published_at >= cutoff,
                Item.fetched_at >= cutoff,
            )
        ]
        if category:
            conditions.append(Item.category == category)
        if exclude_canonical_url:
            conditions.append(Item.canonical_url != exclude_canonical_url)

        trgm_sim = func.greatest(
            func.similarity(Item.title, query),
            func.similarity(Item.summary, query),
        )
        if q_emb is not None:
            vec_sim = func.coalesce(1.0 - Item.embedding.cosine_distance(q_emb), 0.0)
            score_expr = (HYBRID_ALPHA * vec_sim + (1.0 - HYBRID_ALPHA) * trgm_sim).label("hybrid_score")
        else:
            score_expr = trgm_sim.label("hybrid_score")

        stmt = (
            select(Item, score_expr)
            .where(*conditions)
            .order_by(text("hybrid_score DESC"), Item.fetched_at.desc())
            .limit(max(top_k * 2, 12))
        )
        rows = (await session.execute(stmt)).all()

        # Filter out zero-signal rows when no vector is available
        results: List[tuple[Item, float]] = []
        q_lower = query.strip().lower()
        for item, sc in rows:
            sim = float(sc or 0.0)
            if q_lower and (q_lower in (item.title or "").lower() or q_lower in (item.summary or "").lower()):
                sim = min(1.0, sim + 0.15)
            if sim > 0.05 or q_emb is not None:
                results.append((item, round(sim, 4)))
        results.sort(key=lambda pair: pair[1], reverse=True)
        return results[:top_k]

    async def query_v2(
        self,
        session: AsyncSession,
        query: str,
        *,
        category: Optional[str] = None,
        days: int = 14,
        top_k: int = 6,
    ) -> Dict[str, Any]:
        """Item-level hybrid RAG query matching POST /api/v1/rag/query."""
        hits = await self._hybrid_search_items(
            session,
            query,
            category=category,
            days=days,
            top_k=top_k,
            use_vector=True,
        )
        if not hits:
            return {
                "answer": "近段时间暂未检索到相关内容，请尝试扩大天数范围或调整关键词。",
                "tokens_used": 0,
                "sources": [],
            }

        context_parts: List[str] = []
        sources: List[Dict[str, Any]] = []
        for item, sim in hits:
            src_names = [link.source_name for link in (item.source_links or [])]
            dt = item.published_at or item.fetched_at
            date_str = dt.strftime("%Y-%m-%d") if dt else ""
            snippet = (item.summary or item.content or "")[:400]
            context_parts.append(
                f"[{item.category} | {', '.join(src_names) or '信息池'} | {date_str}] {item.title}\n{snippet}"
            )
            sources.append({
                "item_id": str(item.id),
                "category": item.category,
                "title": item.title,
                "url": item.url,
                "source_names": src_names,
                "published_at": item.published_at,
                "similarity": sim,
            })

        prompt = (
            "你是智能知识检索助手。请基于以下历史信息池条目回答用户问题，"
            "如果资料不足以回答请如实说明，并尽量引用具体条目事实。\n\n"
            f"参考条目：\n{chr(10).join(context_parts)}\n\n"
            f"用户问题：{query}\n\n"
            "请用中文简洁准确作答。"
        )
        ai_res = await self.ai_service.call_openai_api(prompt, max_tokens=1024, temperature=0.3)
        answer = (ai_res.get("content") or "").strip()
        usage = ai_res.get("usage") or {}
        tokens_used = int(usage.get("total_tokens", 0)) if isinstance(usage, dict) else 0
        if not answer:
            answer = f"共检索到 {len(sources)} 条相关内容，但未能生成总结回答。"

        return {
            "answer": answer,
            "tokens_used": tokens_used,
            "sources": sources,
        }

    async def search_for_enrichment(
        self,
        query: str,
        *,
        exclude_url: str = "",
        days: int = 90,
        top_k: int = 3,
        use_vector: bool = False,
    ) -> List[Dict[str, Any]]:
        """History search callback for Pass-2 item enrichment (prior_context)."""
        if not query or not query.strip():
            return []
        norm_excl = normalize_url(exclude_url) if exclude_url else ""
        try:
            factory = get_session_factory()
            async with factory() as session:
                hits = await self._hybrid_search_items(
                    session,
                    query,
                    days=days,
                    top_k=top_k,
                    exclude_canonical_url=norm_excl,
                    use_vector=use_vector,
                )
        except Exception as exc:
            logger.warning(f"Enrichment 历史检索失败: {exc}")
            return []

        results: List[Dict[str, Any]] = []
        for item, sim in hits:
            dt = item.published_at or item.fetched_at
            src_names = [link.source_name for link in (item.source_links or [])]
            snippet = (item.summary or item.content or "")[:400]
            if not snippet:
                continue
            results.append({
                "item_id": str(item.id),
                "history_id": str(item.id),
                "date": dt.strftime("%Y-%m-%d") if dt else "未知日期",
                "source": src_names[0] if src_names else item.category,
                "snippet": f"{item.title}：{snippet}",
                "score": sim,
            })
        return results


rag_service = RAGService()
