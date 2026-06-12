import asyncio
import json
import logging
import math
import time
from typing import Any, Dict, List, Optional, Tuple

import aiohttp

from app.core.config import settings
from app.core.redis_client import redis_client
from app.services.ai_service import AIService

logger = logging.getLogger(__name__)


def cosine_similarity(a: List[float], b: List[float]) -> float:
    """余弦相似度（纯Python实现，无numpy依赖）"""
    if len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return dot / (norm_a * norm_b)


class RAGService:
    """RAG检索增强生成服务

    流程:
    1. 获取历史推送记录 → 生成embedding → 存入内存索引
    2. 新推送到达时增量加入索引
    3. 用户提问 → embedding问题 → 余弦相似度搜索 → LLM生成回答
    """

    def __init__(self):
        self.ai_service = AIService()
        # hid -> embedding
        self.embeddings: Dict[str, List[float]] = {}
        # hid -> metadata
        self.metadata: Dict[str, Dict[str, Any]] = {}
        self.initialized = False

    async def initialize(self):
        """启动时从历史记录重建索引"""
        try:
            history = await redis_client.get_all_history()
            count = 0
            for record in history:
                if await self.add_to_index(record, save_to_redis=True):
                    count += 1
            self.initialized = True
            logger.info(f"RAG索引重建完成，共 {count} 条")
        except Exception as e:
            logger.error(f"RAG索引重建失败: {e}")
            # 即使失败也标记为初始化（可查询，只是结果可能为空）
            self.initialized = True

    async def add_to_index(self, record: Dict[str, Any], save_to_redis: bool = True) -> bool:
        """将一条历史记录加入向量索引"""
        try:
            hid = record.get("id")
            if not hid:
                return False
            text = self._prepare_text(record)
            if not text.strip():
                return False
            embedding = await self._get_embedding(text, task="document")
            if not embedding:
                return False
            self.embeddings[hid] = embedding
            self.metadata[hid] = {
                "source": record.get("source", ""),
                "ai_summary": record.get("ai_summary", ""),
                "created_at": record.get("created_at", ""),
                "items_count": record.get("items_count", 0),
            }
            if save_to_redis:
                await redis_client.redis.hset(
                    "rag:embeddings", hid, json.dumps(embedding)
                )
                await redis_client.redis.hset(
                    "rag:metadata", hid, json.dumps(self.metadata[hid])
                )
            return True
        except Exception as e:
            logger.warning(f"添加到RAG索引失败 {record.get('id', '')}: {e}")
            return False

    async def rebuild_from_redis(self):
        """从Redis持久化的embeddings重建内存索引"""
        try:
            raw_embs = await redis_client.redis.hgetall("rag:embeddings")
            raw_meta = await redis_client.redis.hgetall("rag:metadata")
            if not raw_embs:
                logger.info("Redis中无缓存的embeddings，从历史记录重建索引")
                await self.initialize()
                return
            sample_emb = json.loads(next(iter(raw_embs.values())))
            qwen3_dim = 4096
            if len(sample_emb) != qwen3_dim:
                logger.info(f"旧embedding维度({len(sample_emb)})与当前模型({qwen3_dim})不匹配，重建索引")
                await redis_client.redis.delete("rag:embeddings", "rag:metadata")
                await self.initialize()
                return
            for hid, emb_json in raw_embs.items():
                self.embeddings[hid] = json.loads(emb_json)
            for hid, meta_json in raw_meta.items():
                self.metadata[hid] = json.loads(meta_json)
            self.initialized = True
            logger.info(f"RAG索引从Redis恢复完成，共 {len(self.embeddings)} 条")
        except Exception as e:
            logger.warning(f"RAG从Redis恢复失败: {e}，将重建索引")
            await self.initialize()

    async def query(self, question: str, top_k: int = 5) -> Dict[str, Any]:
        """RAG查询：embedding搜索 + LLM生成"""
        if not self.initialized:
            await self.initialize()

        if not self.embeddings:
            return {
                "answer": "暂无历史推送数据，无法检索。请先等待推送完成。",
                "sources": [],
                "tokens_used": 0,
            }

        # 1. 为问题生成embedding
        q_emb = await self._get_embedding(question)
        if not q_emb:
            return {
                "answer": "无法为问题生成向量，请稍后重试。",
                "sources": [],
                "tokens_used": 0,
            }

        # 2. 余弦相似度搜索
        scored: List[Tuple[float, str]] = []
        for hid, emb in self.embeddings.items():
            score = cosine_similarity(q_emb, emb)
            scored.append((score, hid))
        scored.sort(key=lambda x: x[0], reverse=True)
        top = scored[:top_k]

        # 3. 构建LLM上下文
        context_parts = []
        sources = []
        for score, hid in top:
            meta = self.metadata.get(hid, {})
            source_label = meta.get("source", "未知来源")
            date_str = meta.get("created_at", "")[:10]
            summary = meta.get("ai_summary", "")
            snippet = f"[{source_label} {date_str}]\n{summary[:300]}"
            context_parts.append(snippet)
            sources.append({
                "history_id": hid,
                "source": source_label,
                "created_at": meta.get("created_at", ""),
                "ai_summary": summary[:200],
                "score": round(score, 4),
            })

        context = "\n\n---\n\n".join(context_parts)
        prompt = (
            f"你是一个智能问答助手。根据以下历史推送内容回答用户的问题。\n"
            f"如果历史内容不足以回答，请如实说明。\n\n"
            f"历史推送内容：\n{context}\n\n"
            f"用户问题：{question}\n\n"
            f"请用中文回答，简洁准确。"
        )

        # 4. 调用LLM生成回答
        result = await self.ai_service.call_openai_api(
            prompt, max_tokens=1024, temperature=0.3
        )
        answer = result.get("content", "").strip()
        usage = result.get("usage", {})
        tokens_used = (usage or {}).get("total_tokens", 0) if usage else 0

        # 如果没有生成内容，使用简单回退
        if not answer:
            source_names = ", ".join(
                s["source"] for s in sources[:3]
            )
            answer = (
                f"基于 {len(sources)} 条相关历史推送（来自{source_names}），"
                f"未能生成精确回答。可尝试更具体的问题。"
            )

        return {
            "answer": answer,
            "sources": sources,
            "tokens_used": tokens_used,
        }

    def _prepare_text(self, record: Dict[str, Any]) -> str:
        """将历史记录转为可搜索文本"""
        parts = []
        source = record.get("source", "")
        ai_summary = record.get("ai_summary", "")
        items = record.get("items", [])

        if source:
            parts.append(f"来源：{source}")
        if ai_summary:
            parts.append(f"摘要：{ai_summary}")

        for i, item in enumerate(items[:10]):
            title = item.get("title", "")
            hot = item.get("hot", "")
            summary = item.get("summary", "")
            line = f"{i+1}. {title}"
            if hot:
                line += f" [{hot}]"
            if summary:
                line += f" | {summary[:100]}"
            parts.append(line)

        return "\n".join(parts)

    async def _get_embedding(self, text: str, task: str = "query") -> Optional[List[float]]:
        """调用Ollama /api/embeddings 生成向量

        task: "query" → search_query 前缀, "document" → search_document 前缀
        """
        try:
            base = settings.OPENAI_BASE_URL.rstrip("/")
            if base.endswith("/v1"):
                base = base[:-3]
            elif base.endswith("/v1/"):
                base = base[:-4]
            url = f"{base}/api/embeddings"
            embed_model = "qwen3-embedding:8b"
            prefix = "search_query: " if task == "query" else "search_document: "
            payload = {"model": embed_model, "prompt": f"{prefix}{text}"}
            async with aiohttp.ClientSession() as session:
                async with session.post(url, json=payload, timeout=60) as resp:
                    if resp.status != 200:
                        logger.warning(f"Embedding API返回 {resp.status}")
                        return None
                    data = await resp.json()
                    emb = data.get("embedding")
                    if emb and isinstance(emb, list):
                        return emb
                    logger.warning(f"Embedding API返回格式异常: {list(data.keys())}")
                    return None
        except asyncio.TimeoutError:
            logger.warning("Embedding API超时")
            return None
        except Exception as e:
            logger.warning(f"获取Embedding失败: {e}")
            return None


# 全局RAG服务实例
rag_service = RAGService()
