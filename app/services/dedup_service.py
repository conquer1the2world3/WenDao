"""Multi-layer deduplication, URL canonicalization, and score-based selection service.

Combines Horizon's URL canonicalization & cross-source merging with this project's
persistent Redis seen-item tracking.
"""

from __future__ import annotations

import copy
import logging
import re
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from app.core.redis_client import redis_client
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)


class TopicDedupResult(BaseModel):
    """Contract for single-call AI semantic topic deduplication."""

    duplicates: List[List[int]] = Field(default_factory=list)

# Tracking query parameters stripped during URL canonicalization
_TRACKING_PARAM_EXACT = frozenset({
    "fbclid",
    "gclid",
    "dclid",
    "gbraid",
    "wbraid",
    "twclid",
    "msclkid",
    "yclid",
    "mc_cid",
    "mc_eid",
    "mkt_tok",
    "_ga",
    "_gl",
    "_hsenc",
    "_hsmi",
    "igshid",
    "spm",
    "spm_id_from",
    "vd_source",
    "from",
    "isappinstalled",
    "ref",
    "ref_src",
    "ref_url",
    "share_token",
    "share_source",
    "source",
    "s",
    "t",
})

_TRACKING_PARAM_PREFIXES = ("utm_", "mtm_", "pk_", "hsa_")


def normalize_url(url: str) -> str:
    """Canonicalize an HTTP(S) URL for cross-source deduplication.

    - Lowercases scheme and hostname
    - Strips default ports (:80 / :443)
    - Removes fragment and redundant trailing slash
    - Strips tracking parameters (utm_*, fbclid, gclid, spm, etc.)
    - Sorts remaining query parameters deterministically
    """
    raw = (url or "").strip()
    if not raw:
        return ""
    try:
        parsed = urlsplit(raw)
    except ValueError:
        return raw

    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https") or not parsed.hostname:
        return raw

    host = parsed.hostname.rstrip(".").lower()
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"

    try:
        port = parsed.port
    except ValueError:
        port = None
    if (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
        port = None
    netloc = f"{host}:{port}" if port else host

    path = re.sub(r"/{2,}", "/", parsed.path or "")
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")

    kept_params: List[Tuple[str, str]] = []
    for k, v in parse_qsl(parsed.query, keep_blank_values=False):
        kl = k.lower()
        if kl in _TRACKING_PARAM_EXACT or kl.startswith(_TRACKING_PARAM_PREFIXES):
            continue
        kept_params.append((k, v))
    kept_params.sort()
    query = urlencode(kept_params, doseq=True)

    return urlunsplit((scheme, netloc, path, query, ""))


def _item_url(item: Dict[str, Any]) -> str:
    return str(item.get("url") or item.get("link") or "").strip()


def _item_text_len(item: Dict[str, Any]) -> int:
    text = str(item.get("content") or item.get("summary") or "")
    return len(text.strip())


def _dedup_key(item: Dict[str, Any]) -> Optional[str]:
    norm_url = normalize_url(_item_url(item))
    if norm_url:
        return f"url:{norm_url}"
    lw_eid = str(item.get("lingowhale_entry_id") or "").strip()
    if lw_eid:
        return f"lw:{lw_eid}"
    daily_id = str(item.get("daily_id") or "").strip()
    if daily_id:
        return f"daily:{daily_id}"
    title = re.sub(r"\s+", " ", str(item.get("title") or "").strip().lower())
    if title:
        return f"title:{title}"
    return None


def _source_label(item: Dict[str, Any]) -> str:
    return str(
        item.get("origin_sub_name")
        or item.get("feed_title")
        or item.get("source_type")
        or item.get("source")
        or item.get("author")
        or "unknown"
    ).strip()


def deduplicate_items_by_url(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Deduplicate items by canonical URL (or fallback key) without mutating inputs.

    When duplicates are found:
    - Keeps the item with the longest body/summary as primary
    - Fills missing metadata fields (image, images, hot, author, audio_url, etc.)
    - Appends unique secondary summary snippet if meaningfully different
    - Records merged sources in `merged_sources`
    """
    if len(items) <= 1:
        return [copy.deepcopy(it) for it in items]

    groups: Dict[str, List[Dict[str, Any]]] = {}
    ordered_keys: List[str] = []
    unkeyed: List[Dict[str, Any]] = []

    for raw in items:
        item = copy.deepcopy(raw)
        key = _dedup_key(item)
        if key is None:
            unkeyed.append(item)
            continue
        if key not in groups:
            groups[key] = []
            ordered_keys.append(key)
        groups[key].append(item)

    merged_list: List[Dict[str, Any]] = []
    for key in ordered_keys:
        bucket = groups[key]
        if len(bucket) == 1:
            merged_list.append(bucket[0])
            continue

        # Pick richest item as primary (stable on ties)
        primary_idx = max(range(len(bucket)), key=lambda i: _item_text_len(bucket[i]))
        primary = bucket[primary_idx]
        sources: List[str] = []
        primary_src = _source_label(primary)
        if primary_src:
            sources.append(primary_src)

        primary_summary = str(primary.get("summary") or primary.get("content") or "").strip()

        for i, dup in enumerate(bucket):
            if i == primary_idx:
                continue
            dup_src = _source_label(dup)
            if dup_src and dup_src not in sources:
                sources.append(dup_src)

            # Fill missing non-empty metadata fields
            for field in (
                "image", "hot", "author", "feed_title", "audio_url",
                "published_at", "content_html", "viewpoints",
                "origin_sub_name", "origin_sub_id", "origin_source_type", "fallback_url",
            ):
                if not primary.get(field) and dup.get(field):
                    primary[field] = dup[field]

            # Merge image lists
            if dup.get("images"):
                existing_imgs = list(primary.get("images") or [])
                for img in dup["images"]:
                    if img and img not in existing_imgs:
                        existing_imgs.append(img)
                if existing_imgs:
                    primary["images"] = existing_imgs

            # Merge distinct secondary summary
            dup_summary = str(dup.get("summary") or dup.get("content") or "").strip()
            if dup_summary and dup_summary not in primary_summary and len(dup_summary) > 20:
                if primary_summary:
                    primary_summary = f"{primary_summary}\n\n[补充来源] {dup_summary}"
                else:
                    primary_summary = dup_summary

        if primary_summary:
            primary["summary"] = primary_summary
        if len(sources) > 1:
            primary["merged_sources"] = sources
        merged_list.append(primary)

    merged_list.extend(unkeyed)
    return merged_list


async def filter_unseen_items(
    subscription_id: str,
    items: List[Dict[str, Any]],
    *,
    key_suffix: str,
    id_extractor: Callable[[Dict[str, Any]], str],
    ttl_seconds: int = 30 * 24 * 3600,
    max_seen: int = 300,
) -> List[Dict[str, Any]]:
    """Filter out items already recorded in Redis seen cache and update the cache."""
    if not subscription_id or not items:
        return list(items)

    seen_key = f"subscription:{subscription_id}:{key_suffix}"
    seen_ids: set[str] = set()
    try:
        cached = await redis_client.get_cache(seen_key)
        if cached and cached.get("ids"):
            seen_ids = set(cached["ids"])
    except Exception as e:
        logger.warning(f"去重缓存读取失败 ({seen_key}): {e}")

    fresh_ids: List[str] = []
    new_items: List[Dict[str, Any]] = []
    for it in items:
        item_id = (id_extractor(it) or "").strip()
        if not item_id:
            new_items.append(it)
            continue
        fresh_ids.append(item_id)
        if item_id not in seen_ids:
            new_items.append(it)

    if fresh_ids:
        try:
            merged_ids = (fresh_ids + [sid for sid in seen_ids if sid not in fresh_ids])[:max_seen]
            await redis_client.set_cache(seen_key, {"ids": merged_ids}, ttl_seconds)
        except Exception as e:
            logger.warning(f"去重缓存写入失败 ({seen_key}): {e}")

    return new_items


def filter_and_rank_items(
    items: List[Dict[str, Any]],
    *,
    score_threshold: Optional[float] = None,
    max_items: Optional[int] = None,
    keep_unscored: bool = True,
) -> Tuple[List[Dict[str, Any]], Dict[str, int]]:
    """Filter items by AI score threshold, sort descending by score, and apply max_items cap.

    Returns (selected_items, stats) where stats contains raw_total, after_threshold, selected.
    """
    raw_total = len(items)
    if raw_total == 0:
        return [], {"raw_total": 0, "after_threshold": 0, "selected": 0, "filtered_out": 0}

    has_any_score = any(it.get("ai_score") is not None for it in items)

    if score_threshold is not None and has_any_score:
        filtered: List[Dict[str, Any]] = []
        for it in items:
            sc = it.get("ai_score")
            if sc is None:
                if keep_unscored:
                    filtered.append(it)
            else:
                try:
                    if float(sc) >= float(score_threshold):
                        filtered.append(it)
                except (TypeError, ValueError):
                    if keep_unscored:
                        filtered.append(it)
    else:
        filtered = list(items)

    after_threshold = len(filtered)

    if has_any_score:
        # Scored items sorted descending; unscored items placed after scored items in original order
        indexed = list(enumerate(filtered))
        indexed.sort(
            key=lambda pair: (
                0 if pair[1].get("ai_score") is not None else 1,
                -(float(pair[1]["ai_score"]) if pair[1].get("ai_score") is not None else -1.0),
                pair[0],
            )
        )
        ranked = [it for _, it in indexed]
    else:
        ranked = filtered

    if max_items is not None and max_items > 0:
        selected = ranked[:max_items]
    else:
        selected = ranked

    stats = {
        "raw_total": raw_total,
        "after_threshold": after_threshold,
        "selected": len(selected),
        "filtered_out": raw_total - len(selected),
    }
    return selected, stats


class _UnionFind:
    """Disjoint-set with path halving for merging transitively overlapping duplicate groups."""

    def __init__(self, n: int):
        self.parent = list(range(n))

    def find(self, x: int) -> int:
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            if ra < rb:
                self.parent[rb] = ra
            else:
                self.parent[ra] = rb


async def deduplicate_items_by_topic(
    items: List[Dict[str, Any]],
    ai_service: Any,
    *,
    max_candidates: int = 40,
) -> List[Dict[str, Any]]:
    """Single-call AI semantic topic deduplication using Union-Find merging.

    - Skips when len(items) < 3
    - Passes compact [idx] title | tags | summary list to scoring-tier LLM
    - Merges transitively overlapping groups via Union-Find
    - Picks highest-scoring item as primary and merges supplementary context/sources
    - Gracefully falls back to original items on any LLM/parse error
    """
    if len(items) < 3:
        return [copy.deepcopy(it) for it in items]

    head = [copy.deepcopy(it) for it in items[:max_candidates]]
    tail = [copy.deepcopy(it) for it in items[max_candidates:]]

    lines: List[str] = []
    for idx, it in enumerate(head):
        title = str(it.get("title") or "").strip()[:120]
        tags = ", ".join(str(t) for t in (it.get("ai_tags") or [])[:4])
        snippet = str(it.get("ai_item_summary") or it.get("summary") or "").strip()[:160]
        line = f"[{idx}] {title}"
        if tags:
            line += f" | 标签: {tags}"
        if snippet:
            line += f" | 摘要: {snippet}"
        lines.append(line)

    prompt = (
        "请识别下方列表中报道**同一个具体事件或同一条新闻**的重复条目，将它们归为一组。\n"
        "严格原则：\n"
        "1. 只有报道同一事件/同一发布/同一新闻的条目才算重复；\n"
        "2. 同一公司或同一产品的**不同事件**（如不同功能、不同财报/观点）不算重复，切勿误合并；\n"
        "3. 每组至少 2 个索引，只输出严格 JSON：{\"duplicates\": [[0, 3], [2, 5]]}；无重复则返回 {\"duplicates\": []}。\n\n"
        + "\n".join(lines)
    )

    try:
        parsed, err = await ai_service.complete_json(
            prompt,
            TopicDedupResult,
            system_prompt="你是精准的新闻事件聚类助手，只输出合法 JSON，宁漏勿错合并。",
            tier="scoring",
            max_tokens=300,
            temperature=0.0,
        )
        if parsed is None or not parsed.duplicates:
            if err:
                logger.warning(f"AI 主题去重降级返回原列表: {err}")
            return head + tail
    except Exception as exc:
        logger.warning(f"AI 主题去重异常，降级返回原列表: {exc}")
        return head + tail

    n = len(head)
    uf = _UnionFind(n)
    for group in parsed.duplicates:
        valid = [idx for idx in group if isinstance(idx, int) and 0 <= idx < n]
        if len(valid) >= 2:
            anchor = valid[0]
            for other in valid[1:]:
                uf.union(anchor, other)

    clusters: Dict[int, List[int]] = {}
    cluster_order: List[int] = []
    for idx in range(n):
        root = uf.find(idx)
        if root not in clusters:
            clusters[root] = []
            cluster_order.append(root)
        clusters[root].append(idx)

    merged: List[Dict[str, Any]] = []
    for root in cluster_order:
        idxs = clusters[root]
        if len(idxs) == 1:
            merged.append(head[idxs[0]])
            continue

        # Choose primary by highest ai_score (ties broken by earliest index)
        primary_idx = min(
            idxs,
            key=lambda i: (
                0 if head[i].get("ai_score") is not None else 1,
                -(float(head[i]["ai_score"]) if head[i].get("ai_score") is not None else -1.0),
                i,
            ),
        )
        primary = head[primary_idx]
        sources = list(primary.get("merged_sources") or [])
        p_src = _source_label(primary)
        if p_src and p_src not in sources:
            sources.append(p_src)
        merged_titles = list(primary.get("merged_titles") or [])
        p_summary = str(primary.get("summary") or "").strip()

        for i in idxs:
            if i == primary_idx:
                continue
            dup = head[i]
            d_src = _source_label(dup)
            if d_src and d_src not in sources:
                sources.append(d_src)
            d_title = str(dup.get("title") or "").strip()
            if d_title and d_title != primary.get("title") and d_title not in merged_titles:
                merged_titles.append(d_title)
            d_summary = str(dup.get("summary") or "").strip()
            if d_summary and d_summary not in p_summary and len(d_summary) > 20:
                p_summary = f"{p_summary}\n\n[同主题补充] {d_summary}" if p_summary else d_summary

        if p_summary:
            primary["summary"] = p_summary
        if len(sources) > 1:
            primary["merged_sources"] = sources
        if merged_titles:
            primary["merged_titles"] = merged_titles
        merged.append(primary)

    return merged + tail


def apply_balanced_digest(
    items: List[Dict[str, Any]],
    *,
    max_items: Optional[int] = None,
    category_limits: Optional[Dict[str, int]] = None,
    default_category_limit: Optional[int] = None,
    source_limits: Optional[Dict[str, int]] = None,
    default_source_limit: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """Enforce per-category quotas, per-source quotas, and global max_items cap (greedy over input order)."""
    if not items:
        return []
    if not category_limits and not default_category_limit and not source_limits and not default_source_limit:
        return items[:max_items] if (max_items and max_items > 0) else list(items)

    limits = {str(k).lower(): int(v) for k, v in (category_limits or {}).items() if int(v) > 0}
    src_limits = {str(k).lower(): int(v) for k, v in (source_limits or {}).items() if int(v) > 0}
    cat_counts: Dict[str, int] = {}
    src_counts: Dict[str, int] = {}
    selected: List[Dict[str, Any]] = []

    for it in items:
        if max_items and max_items > 0 and len(selected) >= max_items:
            break

        if limits or default_category_limit:
            raw_cat = (
                it.get("category")
                or (it.get("ai_tags")[0] if it.get("ai_tags") else None)
                or it.get("source_type")
                or "other"
            )
            cat = str(raw_cat).strip().lower() or "other"
            cap = limits.get(cat, default_category_limit)
            if cap is not None and cap > 0 and cat_counts.get(cat, 0) >= cap:
                continue
        else:
            cat = ""

        if src_limits or default_source_limit:
            raw_src = (
                it.get("origin_sub_name")
                or it.get("origin_source_type")
                or it.get("feed_title")
                or it.get("source_type")
                or "other"
            )
            src = str(raw_src).strip().lower() or "other"
            s_cap = src_limits.get(src, default_source_limit)
            if s_cap is not None and s_cap > 0 and src_counts.get(src, 0) >= s_cap:
                continue
        else:
            src = ""

        if cat:
            cat_counts[cat] = cat_counts.get(cat, 0) + 1
        if src:
            src_counts[src] = src_counts.get(src, 0) + 1
        selected.append(it)

    return selected
