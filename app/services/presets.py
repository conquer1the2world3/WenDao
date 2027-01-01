"""Curated v2.0 Source presets and multilingual CN/EN tag alias matcher."""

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
            "provider": "zhihu",
            "category": "news",
            "description": "每日知乎全站热榜抓取入池",
            "tags": ["zhihu", "知乎", "热榜", "新闻", "中文", "热点"],
            "fetch_config": {},
            "fetch_cron": "50 7 * * *",
        },
        {
            "id": "lingowhale-daily",
            "name": "语鲸每日日报",
            "provider": "lingowhale",
            "category": "news",
            "description": "语鲸多频道每日聚合日报，支持详情展开与原文抓取",
            "tags": ["lingowhale", "语鲸", "日报", "聚合", "新闻", "ai", "科技"],
            "fetch_config": {
                "lingowhale_limit": 1,
                "include_detail": True,
                "lingowhale_fetch_full_text": True,
            },
            "fetch_cron": "50 7 * * *",
        },
        {
            "id": "hackernews-top",
            "name": "Hacker News 精选",
            "provider": "rss",
            "category": "news",
            "description": "硅谷科技与开源前沿（HN Frontpage RSS），支持全文抽取",
            "tags": ["hn", "hackernews", "ai", "tech", "dev", "opensource", "硅谷", "开源", "科技"],
            "fetch_config": {
                "feed_url": "https://hnrss.org/frontpage",
                "rss_limit": 15,
                "extract_full_text": True,
            },
            "fetch_cron": "0 */2 * * *",
        },
        {
            "id": "v2ex-hot",
            "name": "V2EX 热门技术讨论",
            "provider": "rss",
            "category": "news",
            "description": "通过 RSSHub 抓取 V2EX 热门技术讨论",
            "tags": ["v2ex", "dev", "tech", "编程", "中文", "社区", "开发"],
            "fetch_config": {
                "rsshub_route": "v2ex/topics/hot",
                "feed_url": f"{rsshub}/v2ex/topics/hot",
                "rss_limit": 12,
                "extract_full_text": True,
            },
            "fetch_cron": "50 7 * * *",
        },
        {
            "id": "ai-arxiv-daily",
            "name": "AI 前沿论文 (arXiv cs.AI)",
            "provider": "rss",
            "category": "article",
            "description": "arXiv 人工智能每日最新论文 RSS",
            "tags": ["ai", "llm", "大模型", "论文", "人工智能", "agent", "tech"],
            "fetch_config": {
                "feed_url": "https://rss.arxiv.org/rss/cs.AI",
                "rss_limit": 20,
            },
            "fetch_cron": "0 9 * * 1-5",
        },
        {
            "id": "folo-deep-read",
            "name": "Folo 深度长文精选",
            "provider": "folo",
            "category": "article",
            "description": "Folo 文章视图未读抓取，归入深度文章分类",
            "tags": ["folo", "blog", "文章", "长文", "阅读", "深度", "tech"],
            "fetch_config": {
                "folo_view": "articles",
                "folo_limit": 8,
            },
            "fetch_cron": "50 7 * * *",
        },
        {
            "id": "folo-podcast-en",
            "name": "Folo 英文播客精听",
            "provider": "folo",
            "category": "podcast",
            "description": "Folo 音频视图自动 GPU 转写 + 中文全文翻译 + 重点词汇表",
            "tags": ["folo", "podcast", "播客", "音频", "英语", "英文", "听力"],
            "fetch_config": {
                "folo_view": "audios",
                "folo_limit": 1,
            },
            "fetch_cron": "50 7 * * *",
        },
    ]


def list_presets() -> List[Dict[str, Any]]:
    """Return all built-in curated v2 Source presets."""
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
