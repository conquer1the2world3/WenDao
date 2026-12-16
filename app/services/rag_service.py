import asyncio
import json
import logging
import math
import re
from collections import Counter
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

import aiohttp

from app.core.config import settings
from app.core.redis_client import redis_client
from app.services.ai_service import AIService
from app.services.dedup_service import normalize_url

logger = logging.getLogger(__name__)

# 默认融合权重: 0.7 = 向量, 0.3 = BM25 关键词
HYBRID_ALPHA = 0.7
# 默认分数阈值
DEFAULT_SCORE_THRESHOLD = 0.55
# Source 关键词 boost 幅度
SOURCE_BOOST_DELTA = 0.10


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


class BM25:
    """纯 Python BM25 实现，无外部依赖。

    中文 tokenize 使用重叠字符二元组 (bigram)，
    英文按空白/标点分隔，适合中日韩文无空格文本。
    """

    def __init__(self, k1: float = 1.5, b: float = 0.75):
        self.k1 = k1
        self.b = b
        self.doc_freqs: List[Counter] = []
        self.doc_lengths: List[int] = []
        self.avgdl: float = 0.0
        self.n_docs: int = 0
        self.idf: Dict[str, float] = {}
        self._fitted = False

    def fit(self, corpus: List[str]):
        """从字符串语料构建 BM25 索引"""
        self.doc_freqs = []
        self.doc_lengths = []
        for doc in corpus:
            tokens = self._tokenize(doc)
            self.doc_freqs.append(Counter(tokens))
            self.doc_lengths.append(len(tokens))
        self.n_docs = len(self.doc_freqs)
        self.avgdl = sum(self.doc_lengths) / self.n_docs if self.n_docs > 0 else 0.0

        # 计算 DF + IDF
        df: Dict[str, int] = {}
        for doc_freq in self.doc_freqs:
            for term in doc_freq:
                df[term] = df.get(term, 0) + 1
        self.idf = {
            term: math.log((self.n_docs - freq + 0.5) / (freq + 0.5) + 1.0)
            for term, freq in df.items()
        }
        self._fitted = True

    def scores(self, query: str) -> List[float]:
        """返回所有文档的 BM25 分数列表 (顺序同 corpus)"""
        if not self._fitted or self.n_docs == 0:
            return []
        query_tokens = self._tokenize(query)
        if not query_tokens:
            return [0.0] * self.n_docs

        result = [0.0] * self.n_docs
        for i in range(self.n_docs):
            doc_freq = self.doc_freqs[i]
            doc_len = self.doc_lengths[i]
            score = 0.0
            for term in set(query_tokens):
                tf = doc_freq.get(term, 0)
                if tf == 0:
                    continue
                idf_val = self.idf.get(term, 0.0)
                if idf_val <= 0:
                    continue
                numerator = tf * (self.k1 + 1)
                denominator = tf + self.k1 * (
                    1 - self.b + self.b * doc_len / self.avgdl
                )
                score += idf_val * numerator / denominator
            result[i] = score
        return result

    def _tokenize(self, text: str) -> List[str]:
        """Tokenize 文本。

        中文 (CJK) 字符用重叠 bigram，英文/数字按非字母数字分割。
        """
        if not text:
            return []
        text = text.lower()
        tokens: List[str] = []
        i = 0
        n = len(text)
        while i < n:
            ch = text[i]
            # CJK 统一表意文字
            if '\u4e00' <= ch <= '\u9fff' or '\u3400' <= ch <= '\u4dbf':
                j = i
                while j < n and ('\u4e00' <= text[j] <= '\u9fff' or '\u3400' <= text[j] <= '\u4dbf'):
                    j += 1
                seg = text[i:j]
                # 重叠 bigram
                if len(seg) >= 2:
                    for k in range(len(seg) - 1):
                        tokens.append(seg[k:k+2])
                # 单字也加入（匹配短关键词）
                for c in seg:
                    tokens.append(c)
                i = j
            else:
                # 非 CJK：按非字母数字分割
                j = i
                while j < n and not ('\u4e00' <= text[j] <= '\u9fff' or '\u3400' <= text[j] <= '\u4dbf'):
                    j += 1
                seg = text[i:j]
                for word in re.findall(r'[a-z0-9]+', seg):
                    if word:
                        tokens.append(word)
                i = j
        return tokens


class RAGService:
    """RAG检索增强生成服务

    流程:
    1. 获取历史推送记录 → 生成embedding → 存入内存索引
    2. 新推送到达时增量加入索引
    3. 用户提问 → hybrid 检索 (cosine + BM25) → LLM生成回答
    """

    # 用于 source 加权的常见关键词
    SOURCE_KEYWORDS = {"知乎", "热榜", "语鲸", "日报", "folo", "播客", "社媒", "文章", "通知", "时间线"}

    def __init__(self):
        self.ai_service = AIService()
        # hid -> embedding
        self.embeddings: Dict[str, List[float]] = {}
        # hid -> metadata (含 search_text)
        self.metadata: Dict[str, Dict[str, Any]] = {}
        self.initialized = False
        self.bm25: Optional[BM25] = None
        # hid -> BM25 corpus index 映射
        self._hid_to_idx: Dict[str, int] = {}
        self._bm25_dirty = True

    async def initialize(self):
        """启动时从历史记录重建索引"""
        try:
            history = await redis_client.get_all_history()
            count = 0
            for record in history:
                if await self.add_to_index(record, save_to_redis=True):
                    count += 1
            self._rebuild_bm25()
            self.initialized = True
            logger.info(f"RAG索引重建完成，共 {count} 条")
        except Exception as e:
            logger.error(f"RAG索引重建失败: {e}")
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
            urls = [
                normalize_url(str(it.get("url") or it.get("link") or ""))
                for it in (record.get("items") or [])
                if isinstance(it, dict) and (it.get("url") or it.get("link"))
            ]
            self.embeddings[hid] = embedding
            self.metadata[hid] = {
                "source": record.get("source", ""),
                "ai_summary": record.get("ai_summary", ""),
                "created_at": record.get("created_at", ""),
                "items_count": record.get("items_count", 0),
                "search_text": text,
                "urls": [u for u in urls if u][:20],
            }
            if save_to_redis:
                await redis_client.redis.hset(
                    "rag:embeddings", hid, json.dumps(embedding)
                )
                await redis_client.redis.hset(
                    "rag:metadata", hid, json.dumps(self.metadata[hid])
                )
            self._bm25_dirty = True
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
            expected_dim = settings.EMBEDDING_DIM
            if len(sample_emb) != expected_dim:
                logger.info(
                    f"旧embedding维度({len(sample_emb)})与当前模型"
                    f"({settings.EMBEDDING_MODEL}={expected_dim})不匹配，重建索引"
                )
                await redis_client.redis.delete("rag:embeddings", "rag:metadata")
                await self.initialize()
                return
            for hid, emb_json in raw_embs.items():
                self.embeddings[hid] = json.loads(emb_json)
            for hid, meta_json in raw_meta.items():
                self.metadata[hid] = json.loads(meta_json)
            await self.prune_expired_entries()
            self._rebuild_bm25()
            self.initialized = True
            logger.info(f"RAG索引从Redis恢复完成，共 {len(self.embeddings)} 条")
        except Exception as e:
            logger.warning(f"RAG从Redis恢复失败: {e}，将重建索引")
            await self.initialize()

    async def prune_expired_entries(self, max_age_days: int = 90) -> int:
        """清理已超过历史 TTL（90 天）的孤立 RAG 向量与元数据，防止内存/Redis 泄漏。"""
        cutoff = datetime.now() - timedelta(days=max_age_days)
        stale_hids: List[str] = []
        for hid in list(self.embeddings.keys()):
            meta = self.metadata.get(hid, {})
            created_raw = str(meta.get("created_at") or "").strip()
            if not created_raw:
                continue
            try:
                created_dt = datetime.fromisoformat(created_raw.replace("Z", "+00:00")).replace(tzinfo=None)
                if created_dt < cutoff:
                    stale_hids.append(hid)
            except ValueError:
                continue

        if not stale_hids:
            return 0

        for hid in stale_hids:
            self.embeddings.pop(hid, None)
            self.metadata.pop(hid, None)
        if redis_client.redis:
            try:
                await redis_client.redis.hdel("rag:embeddings", *stale_hids)
                await redis_client.redis.hdel("rag:metadata", *stale_hids)
            except Exception as exc:
                logger.warning(f"清理过期 RAG 索引 Redis 键失败: {exc}")
        self._bm25_dirty = True
        logger.info(f"已清理 {len(stale_hids)} 条过期 RAG 索引记录")
        return len(stale_hids)

    def _collect_hybrid_candidates(
        self,
        question: str,
        q_emb: Optional[List[float]],
        top_k: int,
    ) -> List[Tuple[float, str, float, float]]:
        """双路独立召回（向量 Top-N ∪ BM25 Top-N）+ 混合打分 + Source Boost。"""
        candidate_count = max(30, top_k * 4)

        cos_map: Dict[str, float] = {}
        cos_top_hids: List[str] = []
        if q_emb:
            cos_scored: List[Tuple[float, str]] = []
            for hid, emb in self.embeddings.items():
                sc = cosine_similarity(q_emb, emb)
                cos_map[hid] = sc
                cos_scored.append((sc, hid))
            cos_scored.sort(key=lambda x: x[0], reverse=True)
            cos_top_hids = [hid for _, hid in cos_scored[:candidate_count]]

        bm25_scores: List[float] = self.bm25.scores(question) if self.bm25 else []
        max_bm25 = max(bm25_scores) if bm25_scores else 0.0
        bm25_top_hids: List[str] = []
        if bm25_scores and max_bm25 > 0:
            idx_to_hid = {idx: hid for hid, idx in self._hid_to_idx.items()}
            bm25_ranked = sorted(
                (
                    (sc, idx_to_hid[idx])
                    for idx, sc in enumerate(bm25_scores)
                    if sc > 0 and idx in idx_to_hid
                ),
                key=lambda x: x[0],
                reverse=True,
            )
            bm25_top_hids = [hid for _, hid in bm25_ranked[:candidate_count]]

        candidate_hids = list(dict.fromkeys(cos_top_hids + bm25_top_hids))
        combined: List[Tuple[float, str, float, float]] = []

        for hid in candidate_hids:
            cos_score = cos_map.get(hid, 0.0)
            if bm25_scores and max_bm25 > 0:
                idx = self._hid_to_idx.get(hid)
                bm25_raw = bm25_scores[idx] if idx is not None and idx < len(bm25_scores) else 0.0
                bm25_norm = bm25_raw / max_bm25
            else:
                bm25_norm = 0.0

            if q_emb:
                score = HYBRID_ALPHA * cos_score + (1 - HYBRID_ALPHA) * bm25_norm
            else:
                score = bm25_norm

            meta = self.metadata.get(hid, {})
            source = meta.get("source", "")
            if source:
                for kw in self.SOURCE_KEYWORDS:
                    if kw in question and kw in source:
                        score += SOURCE_BOOST_DELTA
                        break

            combined.append((score, hid, cos_score, bm25_norm))

        combined.sort(key=lambda x: x[0], reverse=True)
        return combined

    async def search_for_enrichment(
        self,
        query: str,
        *,
        exclude_url: str = "",
        days: int = 90,
        top_k: int = 3,
        use_vector: bool = False,
    ) -> List[Dict[str, Any]]:
        """将历史推送索引包装为 Pass-2 富化阶段的 history_search 工具。

        - 默认走零额外延迟的本地 BM25 双语检索（use_vector=True 时融合向量）
        - 严格排除当前条目 URL，限定回溯天数，返回带明确日期溯源的最多 top_k 条结果
        """
        if not query or not query.strip():
            return []
        if not self.metadata:
            return []
        if self._bm25_dirty or self.bm25 is None:
            self._rebuild_bm25()
            self._bm25_dirty = False

        q_emb = await self._get_embedding(query, task="query") if (use_vector and self.embeddings) else None
        combined = self._collect_hybrid_candidates(query, q_emb, top_k=max(top_k * 3, 10))
        norm_exclude = normalize_url(exclude_url) if exclude_url else ""
        cutoff = datetime.now() - timedelta(days=max(1, min(int(days), 365)))

        results: List[Dict[str, Any]] = []
        for score, hid, _, _ in combined:
            if score <= 0:
                continue
            meta = self.metadata.get(hid, {})
            created_raw = str(meta.get("created_at") or "").strip()
            if created_raw:
                try:
                    dt = datetime.fromisoformat(created_raw.replace("Z", "+00:00")).replace(tzinfo=None)
                    if dt < cutoff:
                        continue
                except ValueError:
                    pass
            if norm_exclude:
                hist_urls = meta.get("urls") or []
                if norm_exclude in hist_urls:
                    continue
            snippet = str(meta.get("ai_summary") or meta.get("search_text") or "").strip()[:500]
            if not snippet:
                continue
            results.append({
                "history_id": hid,
                "date": created_raw[:10] if created_raw else "未知日期",
                "source": meta.get("source", "历史推送"),
                "snippet": snippet,
                "score": round(score, 4),
            })
            if len(results) >= top_k:
                break
        return results

    async def query(
        self,
        question: str,
        top_k: int = 5,
        score_threshold: float = DEFAULT_SCORE_THRESHOLD,
    ) -> Dict[str, Any]:
        """RAG查询：hybrid 检索 (cosine + BM25) + source boost + LLM生成"""
        if not self.initialized:
            await self.initialize()

        if not self.embeddings:
            return {
                "answer": "暂无历史推送数据，无法检索。请先等待推送完成。",
                "sources": [],
                "tokens_used": 0,
            }

        # 若 BM25 脏了则重建
        if self._bm25_dirty:
            self._rebuild_bm25()
            self._bm25_dirty = False

        # 1. 为问题生成 embedding（向量不可用时自动降级纯 BM25 检索）
        q_emb = await self._get_embedding(question, task="query")
        if not q_emb and not self.bm25:
            return {
                "answer": "无法为问题生成向量，请稍后重试。",
                "sources": [],
                "tokens_used": 0,
            }

        # 2-5. 双路独立召回 + 融合打分 + Source Boost
        combined = self._collect_hybrid_candidates(question, q_emb, top_k=top_k)

        # 6. 排序 + 阈值过滤
        passed = [c for c in combined if c[0] >= score_threshold][:top_k]

        # 7. 构建 LLM 上下文
        context_parts = []
        sources = []
        for score, hid, cos_score, bm25_norm in passed:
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

        # 8. 调用 LLM 生成回答
        result = await self.ai_service.call_openai_api(
            prompt, max_tokens=1024, temperature=0.3
        )
        answer = result.get("content", "").strip()
        usage = result.get("usage", {})
        tokens_used = (usage or {}).get("total_tokens", 0) if usage else 0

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
        """将历史记录转为可搜索文本 —— 精简关键词密度版"""
        parts = []
        source = record.get("source", "")
        ai_summary = record.get("ai_summary", "")
        items = record.get("items", [])

        if source:
            parts.append(source)
        if ai_summary:
            parts.append(ai_summary)

        # 纳入最多 10 条条目标题与精简摘要，提高专有名词与细节召回
        for item in items[:10]:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "").strip()
            summary = str(item.get("ai_item_summary") or item.get("summary") or "").strip()
            if title and len(title) >= 4:
                if summary:
                    parts.append(f"{title}：{summary[:100]}")
                else:
                    parts.append(title)

        return "\n".join(parts)

    def _rebuild_bm25(self):
        """从当前 metadata 重建 BM25 索引"""
        if not self.metadata:
            self.bm25 = None
            self._hid_to_idx = {}
            return
        corpus: List[str] = []
        self._hid_to_idx = {}
        ordered_hids = list(self.embeddings.keys()) if self.embeddings else list(self.metadata.keys())
        for hid in self.metadata.keys():
            if hid not in self._hid_to_idx and hid not in ordered_hids:
                ordered_hids.append(hid)
        for i, hid in enumerate(ordered_hids):
            meta = self.metadata.get(hid, {})
            text = (
                meta.get("search_text", "")
                or meta.get("ai_summary", "")
                or meta.get("source", "")
            )
            corpus.append(text)
            self._hid_to_idx[hid] = i
        self.bm25 = BM25()
        self.bm25.fit(corpus)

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
            embed_model = settings.EMBEDDING_MODEL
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
