"""Curated subscription presets and multilingual CN/EN tag alias matcher.

Adapted from Horizon's src/setup/presets.py and src/setup/tag_aliases.py.
"""

from __future__ import annotations

import copy
import re
from typing import Any, Dict, List, Optional

from app.core.config import settings

# Bidirectional CN/EN interest tag aliases
TAG_ALIASES: List[List[str]] = [
    ["ai", "llm", "大模型", "人工智能", "机器学习", "深度学习", "agent", "智能体", "gpt", "qwen", "claude", "gemini"],
    ["opensource", "开源", "github", "框架", "工具"],
    ["tech", "科技", "技术", "极客", "互联网", "数码"],
    ["dev", "开发", "编程", "工程", "架构", "后端", "前端", "全栈", "程序员", "code", "software"],
    ["rss", "博客", "blog", "文章", "深度", "长文", "阅读"],
    ["news", "新闻", "热点", "热榜", "头条", "资讯", "日报", "简报"],
    ["zhihu", "知乎", "社区", "讨论", "中文"],
    ["lingowhale", "语鲸", "聚合"],
    ["folo", "follow", "时间线"],
    ["podcast", "播客", "音频", "audio", "英语", "听力", "英文"],
    ["hn", "hackernews", "hacker news", "硅谷", "创业", "startup"],
    ["v2ex", "论坛", "国内社区"],
    ["finance", "财经", "金融", "投资", "商业", "经济"],
]

_ALIAS_MAP: Dict[str, List[str]] = {}
for _group in TAG_ALIASES:
    _norm_group = [t.lower() for t in _group]
    for _term in _norm_group:
        _ALIAS_MAP[_term] = _norm_group


def _build_presets() -> List[Dict[str, Any]]:
    rsshub = settings.RSSHUB_BASE_URL.rstrip("/")
    return [
        {
            "id": "zhihu-hot",
            "name": "知乎热榜精选",
            "category": "news",
            "description": "每日知乎全站热榜，开启 Pass-1 评分过滤水帖并持久去重",
            "tags": ["zhihu", "知乎", "热榜", "新闻", "中文", "热点"],
            "subscription": {
                "name": "知乎热榜精选",
                "type": "news",
                "ai_style": "normal",
                "notification_method": "telegram",
                "cron_expression": "0 9,18 * * *",
                "config": {
                    "source": "zhihu_hotlist",
                    "profile": "zhihu",
                    "score_threshold": 6.0,
                    "max_items": 8,
                    "dedup_seen": True,
                },
            },
        },
        {
            "id": "lingowhale-daily",
            "name": "语鲸每日日报",
            "category": "news",
            "description": "语鲸多频道每日聚合日报，支持深度富化与历史脉络追踪",
            "tags": ["lingowhale", "语鲸", "日报", "聚合", "新闻", "ai", "科技"],
            "subscription": {
                "name": "语鲸每日日报",
                "type": "news",
                "ai_style": "detailed",
                "notification_method": "telegram",
                "cron_expression": "30 8 * * *",
                "config": {
                    "source": "lingowhale_daily",
                    "profile": "lingowhale",
                    "lingowhale_limit": 1,
                    "include_detail": True,
                    "lingowhale_use_ai": True,
                    "dedup_seen": True,
                },
            },
        },
        {
            "id": "hackernews-top",
            "name": "Hacker News 精选",
            "category": "tech",
            "description": "硅谷科技与开源前沿（HN Frontpage RSS），评分过滤 + 主题去重 + 全文抽取",
            "tags": ["hn", "hackernews", "ai", "tech", "dev", "opensource", "硅谷", "开源", "科技"],
            "subscription": {
                "name": "Hacker News 精选",
                "type": "rss",
                "ai_style": "concise",
                "notification_method": "telegram",
                "cron_expression": "0 9 * * *",
                "config": {
                    "feed_url": "https://hnrss.org/frontpage",
                    "rss_limit": 15,
                    "profile": "rss-tech",
                    "score_threshold": 6.5,
                    "max_items": 8,
                    "topic_dedup": True,
                    "enable_enrichment": True,
                    "extract_full_text": True,
                },
            },
        },
        {
            "id": "v2ex-hot",
            "name": "V2EX 热门技术讨论",
            "category": "community",
            "description": "通过自建 RSSHub 订阅 V2EX 热门技术贴，AI 过滤灌水帖",
            "tags": ["v2ex", "dev", "tech", "编程", "中文", "社区", "开发"],
            "subscription": {
                "name": "V2EX 热门技术",
                "type": "rss",
                "ai_style": "concise",
                "notification_method": "telegram",
                "cron_expression": "0 10,20 * * *",
                "config": {
                    "rsshub_route": "v2ex/topics/hot",
                    "feed_url": f"{rsshub}/v2ex/topics/hot",
                    "rss_limit": 12,
                    "profile": "rss-tech",
                    "score_threshold": 6.0,
                    "max_items": 8,
                },
            },
        },
        {
            "id": "ai-arxiv-daily",
            "name": "AI 前沿论文 (arXiv cs.AI)",
            "category": "ai",
            "description": "arXiv 人工智能每日最新论文，高阈值精选 + 块级技术价值解读",
            "tags": ["ai", "llm", "大模型", "论文", "人工智能", "agent", "tech"],
            "subscription": {
                "name": "AI 前沿论文",
                "type": "rss",
                "ai_style": "detailed",
                "notification_method": "telegram",
                "cron_expression": "0 10 * * 1-5",
                "config": {
                    "feed_url": "https://rss.arxiv.org/rss/cs.AI",
                    "rss_limit": 20,
                    "profile": "rss-tech",
                    "score_threshold": 6.8,
                    "max_items": 6,
                    "topic_dedup": True,
                    "enable_enrichment": True,
                },
            },
        },
        {
            "id": "folo-deep-read",
            "name": "Folo 深度长文精选",
            "category": "reading",
            "description": "Folo 文章视图未读精选，结合头-中-尾采样与深度富化",
            "tags": ["folo", "blog", "文章", "长文", "阅读", "深度", "tech"],
            "subscription": {
                "name": "Folo 深度长文精选",
                "type": "folo",
                "ai_style": "detailed",
                "notification_method": "telegram",
                "cron_expression": "0 21 * * *",
                "config": {
                    "folo_view": "articles",
                    "folo_limit": 8,
                    "profile": "folo-article",
                    "score_threshold": 6.0,
                    "max_items": 6,
                    "enable_enrichment": True,
                },
            },
        },
        {
            "id": "daily-digest-pool",
            "name": "每日综合资讯池",
            "category": "news",
            "description": "汇总池内所有图文资讯（Folo/语鲸/知乎/RSS），三层跨源去重 + 统一评分精选（多媒体另算）",
            "tags": ["pool", "综合池", "聚合", "digest", "news", "ai", "科技", "去重"],
            "subscription": {
                "name": "每日综合资讯池",
                "type": "digest_pool",
                "ai_style": "detailed",
                "notification_method": "telegram",
                "cron_expression": "0 8 * * *",
                "config": {
                    "pool_id": "default",
                    "profile": "folo-article",
                    "score_threshold": 6.0,
                    "max_items": 15,
                    "default_source_limit": 5,
                    "dedup_seen": True,
                    "topic_dedup": True,
                    "enable_scoring": True,
                    "enable_enrichment": True,
                    "enrich_top_n": 6,
                },
            },
        },
        {
            "id": "folo-podcast-en",
            "name": "Folo 英文播客精听",
            "category": "podcast",
            "description": "Folo 音频视图自动 GPU 转写 + 中文双语摘要 + 重点词汇表",
            "tags": ["folo", "podcast", "播客", "音频", "英语", "英文", "听力"],
            "subscription": {
                "name": "Folo 英文播客精听",
                "type": "folo",
                "ai_style": "normal",
                "notification_method": "telegram",
                "cron_expression": "0 8 * * *",
                "config": {
                    "folo_view": "audios",
                    "folo_limit": 1,
                },
            },
        },
    ]


def list_presets() -> List[Dict[str, Any]]:
    """Return all built-in curated presets."""
    return copy.deepcopy(_build_presets())


def get_preset(preset_id: str) -> Optional[Dict[str, Any]]:
    pid = (preset_id or "").strip().lower()
    for p in _build_presets():
        if p["id"].lower() == pid:
            return copy.deepcopy(p)
    return None


def _term_in_query(term: str, query_lower: str) -> bool:
    """Use word-boundary regex for short <=2-char ASCII tags so 'ai'/'go' don't false-match substrings."""
    if term.isascii() and len(term) <= 2:
        return bool(re.search(rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])", query_lower))
    return term in query_lower


def match_presets(interests: str, limit: int = 5) -> List[Dict[str, Any]]:
    """Match free-form CN/EN interest description against presets using weighted tag aliases."""
    q = (interests or "").strip().lower()
    all_presets = _build_presets()
    if not q:
        return copy.deepcopy(all_presets[:limit])

    # Expand user query terms via bidirectional TAG_ALIASES
    expanded_terms: set[str] = set()
    for term, group in _ALIAS_MAP.items():
        if _term_in_query(term, q):
            expanded_terms.update(group)

    scored: List[tuple[float, int, Dict[str, Any]]] = []
    for idx, preset in enumerate(all_presets):
        score = 0.0
        cat = preset["category"].lower()
        if _term_in_query(cat, q) or cat in expanded_terms:
            score += 1.0

        matched_tags = 0
        for tag in preset["tags"]:
            tl = tag.lower()
            if _term_in_query(tl, q) or tl in expanded_terms:
                matched_tags += 1
        score += matched_tags * 0.5

        desc = (preset["name"] + " " + preset["description"]).lower()
        for tok in re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]{2,}", q):
            if tok in desc:
                score += 0.3

        if score > 0:
            item = copy.deepcopy(preset)
            item["match_score"] = round(score, 2)
            scored.append((score, -idx, item))

    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return [item for _, _, item in scored[:limit]]


def build_subscription_body_from_preset(
    preset_id: str,
    *,
    name: Optional[str] = None,
    cron_expression: Optional[str] = None,
    ai_style: Optional[str] = None,
    notification_method: Optional[str] = None,
    config_overrides: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Produce a SubscriptionCreate-compatible dict from a preset with optional overrides."""
    preset = get_preset(preset_id)
    if not preset:
        return None
    body = copy.deepcopy(preset["subscription"])
    if name:
        body["name"] = name.strip()[:100]
    if cron_expression is not None:
        body["cron_expression"] = cron_expression or None
    if ai_style:
        body["ai_style"] = ai_style
    if notification_method:
        body["notification_method"] = notification_method
    if config_overrides:
        cfg = dict(body.get("config") or {})
        cfg.update(config_overrides)
        body["config"] = cfg
    return body
