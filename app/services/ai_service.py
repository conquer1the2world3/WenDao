import asyncio
import json
import logging
import re
from typing import Any, Dict, List, Optional, Tuple, Type, TypeVar

from pydantic import BaseModel, ValidationError

from app.core.config import settings
from app.models.content import ContentAnalysis
from app.services.ai_tokens import record_error as record_ai_error
from app.services.ai_tokens import record_usage as record_ai_usage
from app.services.ai_utils import (
    UNTRUSTED_INPUT_RULE,
    is_ollama_endpoint,
    parse_json_response,
    select_content,
    strip_think_tags,
)

logger = logging.getLogger(__name__)

_ModelT = TypeVar("_ModelT", bound=BaseModel)


class EnrichedBlockOutput(BaseModel):
    id: str
    content: str = ""
    history_refs: List[str] = []


class BaseBlocksOutput(BaseModel):
    blocks: List[EnrichedBlockOutput] = []


class ToolBlockOutput(BaseModel):
    content: str = ""
    history_refs: List[str] = []


def _is_temperature_unsupported(exc: Exception) -> bool:
    msg = str(exc).lower()
    return "temperature" in msg and any(
        kw in msg for kw in ("unsupported", "not support", "not allowed", "only the default", "invalid")
    )


def _is_token_limit_unsupported(exc: Exception) -> bool:
    msg = str(exc).lower()
    return "max_tokens" in msg and "max_completion_tokens" in msg


def _model_prefers_max_completion_tokens(model: str) -> bool:
    ml = (model or "").lower()
    return any(ml.startswith(prefix) or f"/{prefix}" in ml for prefix in ("o1", "o3", "o4", "gpt-5"))

DEFAULT_SCORING_RUBRIC = """评分标准（0-10分，可使用一位小数；请拉开区分度，正常有阅读价值的内容应落在 6.0-8.0 区间）：
- 8.5-10分：行业重大突破、核心技术/模型发布、重磅政策/财经事件、高深度一手分析或硬核复盘
- 6.5-8.4分：值得阅读的行业动态、实用产品/工具更新、有信息增量的新闻报道、高质量教程或观点分享
- 4.5-6.4分：常规资讯、小幅版本更新、一般性社区讨论或已有事件的后续跟进
- 0-4.4分：明显标题党、纯水帖、营销软文、情绪宣泄、无实质信息的碎片转发"""

FOLO_AI_DATA_BUDGET = 4500
_SOURCE_SUFFIX_RE = re.compile(r"\s*[-–—|]\s*(Telegram Channel|YouTube|RSSHub|WeChat|知乎)\s*$", re.I)

STYLE_PRESETS: Dict[str, Dict[str, Any]] = {
    "concise": {
        "prompt": (
            "你是一个新闻摘要助手。下面是自动抓取的新闻话题列表。\n"
            "请通读所有话题，按以下格式生成一份极简速览：\n"
            "\n"
            "📌 今日一句话：用一句话概括今天的整体走向\n"
            "\n"
            "【你判断的主题】—— 一句话概括该领域今日动向\n"
            "【另一主题】—— 一句话概括\n"
            "\n"
            "💡 一句话总结\n"
            "\n"
            "要求：\n"
            "• 根据内容自行判断覆盖哪些主题，不要使用数据中已有的分类名称\n"
            "• 不需要罗列具体标题，专注概括性描述\n"
            "• 不要编造内容，只基于提供的数据做总结\n"
            "• 直接输出，不要开头解释\n"
            "• 如果列表中没有内容，直接输出「暂无数据」\n"
            "• 总字数不超过150字\n"
            "• 使用纯文本格式，不要Markdown\n\n"
            "{data_str}"
        ),
        "temperature": 0.3,
        "max_tokens": 1000,
        "top_p": 0.85,
        "frequency_penalty": 0.0,
        "presence_penalty": 0.0,
    },
    "normal": {
        "prompt": (
            "你是一个新闻简报助手。下面是自动抓取的新闻话题列表。\n"
            "请通读所有话题，按主题自行分类，生成一份日报简报：\n"
            "\n"
            "📋 今日概览：用2-3句话总结今天的整体趋势\n"
            "\n"
            "📊【你判断的主题名称】\n"
            "一段话概括该领域今天的重要动态\n"
            "\n"
            "📊【另一主题名称】\n"
            "一段话概括（格式同上）\n"
            "\n"
            "💡 一句话点评\n"
            "\n"
            "要求：\n"
            "• 根据内容自行判断分类（如：科技、社会、国际等），不要使用数据中已有的分类名称\n"
            "• 每段摘要覆盖该分类的主要动态，不是罗列新闻标题\n"
            "• 如果引用具体标题，必须来自数据列表，不得编造\n"
            "• 直接输出，不要多余开场白\n"
            "• 总字数不超过400字\n"
            "• 使用纯文本格式，不要Markdown\n\n"
            "{data_str}"
        ),
        "temperature": 0.4,
        "max_tokens": 1000,
        "top_p": 0.9,
        "frequency_penalty": 0.0,
        "presence_penalty": 0.0,
    },
    "detailed": {
        "prompt": (
            "你是一个深度新闻分析助手。下面是自动抓取的新闻话题列表。\n"
            "请通读所有话题，自行按主题分类，生成一份深度日报分析：\n"
            "\n"
            "📈 趋势概览：用一段话（100字左右）分析整体的分布趋势，"
            "提到主要涉及的领域、话题之间的关联性\n"
            "\n"
            "📊【你判断的主题名称】\n"
            "2-3段深入分析：该领域今天有哪些关键动态？反映了什么趋势？值得关注的是什么？\n"
            "\n"
            "📊【另一主题名称】\n"
            "同上格式\n"
            "\n"
            "📌 今日全景：一段话总结各领域之间的关联和信息格局\n"
            "\n"
            "要求：\n"
            "• 根据内容自行判断分类，不要使用数据中已有的分类\n"
            "• 每个分类输出分析性段落，不是罗列新闻标题\n"
            "• 分析必须基于实际内容，不要编造不在数据中的事实\n"
            "• 总字数不超过800字\n"
            "• 使用纯文本格式，不要Markdown\n\n"
            "{data_str}"
        ),
        "temperature": 0.5,
        "max_tokens": 1600,
        "top_p": 0.95,
        "frequency_penalty": 0.0,
        "presence_penalty": 0.0,
    },
    "humorous": {
        "prompt": (
            "你是一个幽默的新闻评论员。下面是自动抓取的新闻话题列表。\n"
            "请通读所有话题，用风趣的语言写一段热点吐槽：\n"
            "\n"
            "😏 今日槽点：一句犀利的整体吐槽（30字内）\n"
            "\n"
            "【你判断的主题】—— 一段有趣的领域点评\n"
            "\n"
            "【另一主题】—— 一段点评\n"
            "\n"
            "👀 顺便一提：一句话带过其他值得注意的动向\n"
            "\n"
            "要求：\n"
            "• 根据内容自行判断分类，不要使用数据中已有的分类名称\n"
            "• 点评要基于实际内容，取趣味角度\n"
            "• 不要编造不在数据中的事实\n"
            "• 不是罗列新闻标题，而是对整体内容做幽默点评\n"
            "• 不要过于刻薄\n"
            "• 总字数不超过300字\n"
            "• 使用纯文本格式，不要Markdown\n\n"
            "{data_str}"
        ),
        "temperature": 0.5,
        "max_tokens": 800,
        "top_p": 1.0,
        "frequency_penalty": 0.2,
        "presence_penalty": 0.0,
    },
    "en_concise": {
        "prompt": (
            "You are a news summary assistant. Below is a list of today's hot topics from Zhihu Hot List, fetched by AI.\n"
            "Read through all topics and generate a minimal quick-scan:\n"
            "\n"
            "📌 Trend in one line: Summarize today's hot trend in one sentence (under 15 words)\n"
            "🔥 Hottest: \"Title\" (heat value) — Directly quote the hottest topic from the data\n"
            "👀 Also watch: \"Title\" (heat value) — Another topic worth watching\n"
            "\n"
            "Strict rules:\n"
            "• ALL quoted titles MUST come from the data below. Do NOT fabricate.\n"
            "• If the list is empty, output \"No data\"\n"
            "• Keep under 100 words total\n"
            "• Use plain text only. Do NOT use any Markdown formatting.\n"
            "• Output directly, no preamble\n\n"
            "{data_str}"
        ),
        "temperature": 0.3,
        "max_tokens": 1000,
        "top_p": 0.85,
        "frequency_penalty": 0.0,
        "presence_penalty": 0.0,
    },
    "en_normal": {
        "prompt": (
            "You are a daily briefing assistant. Below is today's hot topics list from Zhihu Hot List, including titles, heat values, and summaries.\n"
            "Read through all topics and generate a daily briefing in this format:\n"
            "\n"
            "📋 Today's Overview: 2-3 sentences describing today's hot trends. Mention key domains and heat distribution.\n"
            "\n"
            "📊 Top 3 Ranking:\n"
            "1. \"Title\" — Heat value\n"
            "   Comment: One-sentence take based on heat value and summary\n"
            "2. \"Title\" — Heat value\n"
            "   Comment: One-sentence take based on heat value and summary\n"
            "3. \"Title\" — Heat value\n"
            "   Comment: One-sentence take based on heat value and summary\n"
            "\n"
            "💡 Bottom line: A brief take on today's topic landscape\n"
            "\n"
            "Strict rules:\n"
            "• ALL quoted titles MUST come from the data below. Do NOT fabricate.\n"
            "• Comments must reference actual heat values and summaries\n"
            "• Use plain text only. Do NOT use any Markdown formatting.\n"
            "• Keep under 300 words total\n\n"
            "{data_str}"
        ),
        "temperature": 0.4,
        "max_tokens": 500,
        "top_p": 0.9,
        "frequency_penalty": 0.0,
        "presence_penalty": 0.0,
    },
    "en_detailed": {
        "prompt": (
            "You are a deep news analysis assistant. Below is today's hot topics list from Zhihu Hot List, with titles, heat values, summaries, and links.\n"
            "Read through all topics and generate a detailed analysis:\n"
            "\n"
            "📈 Trend Overview: One paragraph (~100 words) analyzing today's overall hot topic distribution. Mention key domains and connections between topics.\n"
            "\n"
            "🔍 Top 3 Deep Dive:\n"
            "\n"
            "1. \"Title\"\n"
            "   Heat: value\n"
            "   Background: What is this topic about? (based on summary)\n"
            "   Analysis: Why is this trending? What trend does it reflect?\n"
            "   Impact: What follow-up impact might this have?\n"
            "\n"
            "2. \"Title\" (same format)\n"
            "\n"
            "3. \"Title\" (same format)\n"
            "\n"
            "📌 Also Notable: 1-3 one-liners on other topics worth watching\n"
            "\n"
            "Strict rules:\n"
            "• ALL quoted titles MUST come from the data below. Do NOT fabricate.\n"
            "• Background/analysis/impact must be inferred from the actual data, not fabricated\n"
            "• Each deep dive entry: minimum 3 sentences\n"
            "• Use plain text only. Do NOT use any Markdown formatting.\n"
            "• Keep under 800 words total\n\n"
            "{data_str}"
        ),
        "temperature": 0.5,
        "max_tokens": 1200,
        "top_p": 0.95,
        "frequency_penalty": 0.0,
        "presence_penalty": 0.0,
    },
    "en_humorous": {
        "prompt": (
            "You are a witty news commentator. Below is today's hot topics list from Zhihu Hot List.\n"
            "Read through all topics and write a humorous roast:\n"
            "\n"
            "😏 Today's Roast: One sharp overall roast (under 30 words)\n"
            "\n"
            "🔥 Hot Takes:\n"
            "\n"
            "1. \"Title\" (Heat value)\n"
            "   Funny take: A clever or sarcastic comment\n"
            "\n"
            "2. \"Title\" (Heat value)\n"
            "   Funny take: Same style\n"
            "\n"
            "3. \"Title\" (Heat value)\n"
            "   Funny take: Same style\n"
            "\n"
            "👀 By the way: One-liner about other topics\n"
            "\n"
            "Strict rules:\n"
            "• ALL quoted titles MUST come from the data below. Do NOT fabricate.\n"
            "• Humor is fine but don't make up facts\n"
            "• Use plain text only. Do NOT use any Markdown formatting.\n"
            "• Keep under 400 words total\n\n"
            "{data_str}"
        ),
        "temperature": 0.7,
        "max_tokens": 1200,
        "top_p": 1.0,
        "frequency_penalty": 0.2,
        "presence_penalty": 0.0,
    },
}

LINGOWHALE_STYLE_PRESETS: Dict[str, Dict[str, Any]] = {
    "concise": {
        "prompt": (
            "你是一个日报摘要助手。以下是一组来自多个信息源的新闻简报。\n"
            "请通读所有内容，然后生成一份极简日报概览：\n"
            "\n"
            "📌 今日要点（一句话概括今天整体内容）\n"
            "\n"
            "【自行判断的主题】—— 一句话概括该领域今日动向\n"
            "【另一主题】—— 一句话概括\n"
            "\n"
            "💡 一句话总结\n"
            "\n"
            "要求：\n"
            "• 根据内容自行判断覆盖哪些主题，不要使用数据中已有的分类名称\n"
            "• 不需要罗列具体新闻标题，专注概括性描述\n"
            "• 直接输出，不要开头解释\n"
            "• 不超过150字\n\n"
            "{data_str}"
        ),
        "temperature": 0.3,
        "max_tokens": 1000,
        "top_p": 0.85,
        "frequency_penalty": 0.0,
        "presence_penalty": 0.0,
    },
    "normal": {
        "prompt": (
            "你是一个日报摘要助手。以下是一组来自多个信息源的新闻简报。\n"
            "请通读所有内容，然后按主题自行分类，生成一份日报摘要：\n"
            "\n"
            "输出格式：\n"
            "📊 【分类名称】\n"
            "一段话概括该领域今天的重要动态（不逐条列举新闻标题）\n"
            "\n"
            "📊 【另一分类名称】\n"
            "一段话概括（格式同上）\n"
            "\n"
            "📌 整体小结：一句话总结今天的信息分布\n"
            "\n"
            "要求：\n"
            "• 根据内容主题自己判断分类（如：科技、经济、社会、国际等），不要使用数据中已有的分类名称\n"
            "• 每段摘要覆盖该分类的主要动态，不是罗列新闻标题\n"
            "• 直接输出，不要多余开场白\n"
            "• 不超过400字\n\n"
            "{data_str}"
        ),
        "temperature": 0.4,
        "max_tokens": 1000,
        "top_p": 0.9,
        "frequency_penalty": 0.0,
        "presence_penalty": 0.0,
    },
    "detailed": {
        "prompt": (
            "你是一个深度日报分析助手。以下是一组来自多个信息源的新闻简报。\n"
            "请通读所有内容，自行按主题分类，生成一份深度日报分析：\n"
            "\n"
            "📊 【分类名称】\n"
            "2-3 段深入分析：该领域今天有哪些关键动态？反映了什么趋势？值得关注的是什么？\n"
            "\n"
            "📊 【另一分类名称】\n"
            "同上格式\n"
            "\n"
            "📌 今日全景：一段话总结今天各领域之间的关联和信息格局\n"
            "\n"
            "要求：\n"
            "• 根据内容自行分类，不要使用数据中已有的分类\n"
            "• 每个分类输出分析性段落，不是罗列新闻标题\n"
            "• 基于实际内容分析，不编造\n"
            "• 不超过800字\n\n"
            "{data_str}"
        ),
        "temperature": 0.5,
        "max_tokens": 1600,
        "top_p": 0.95,
        "frequency_penalty": 0.0,
        "presence_penalty": 0.0,
    },
    "humorous": {
        "prompt": (
            "你是一个风趣的日报评论员。以下是一组来自多个信息源的新闻简报。\n"
            "请通读所有内容，用轻松幽默的语言写一段日报点评：\n"
            "\n"
            "😏 今日槽点：一句犀利的整体吐槽（30字内）\n"
            "\n"
            "【自行判断的主题】—— 一段有趣的领域点评（不罗列新闻）\n"
            "\n"
            "【另一主题】—— 一段点评\n"
            "\n"
            "👀 顺便一提：一句话带过其他值得注意的动向\n"
            "\n"
            "要求：\n"
            "• 自行判断分类，不要用数据中已有的分类\n"
            "• 点评基于实际内容，取趣味角度\n"
            "• 不是罗列新闻标题，而是对整体内容做幽默点评\n"
            "• 不要过于刻薄\n"
            "• 不超过300字\n\n"
            "{data_str}"
        ),
        "temperature": 0.5,
        "max_tokens": 800,
        "top_p": 1.0,
        "frequency_penalty": 0.2,
        "presence_penalty": 0.0,
    },
}


def _build_folo_items_text(items: list) -> str:
    """拼给 Folo AI 摘要的条目文本。

    总量必须控制在 FOLO_AI_DATA_BUDGET 内：实测输入超过约 5000 字时，
    qwen3.5 会放弃编号格式改成连成一段的流水账。
    """
    count = max(1, len(items))
    per_item = FOLO_AI_DATA_BUDGET // count
    title_len = min(80, max(20, per_item // 2))
    source_len = min(24, max(0, per_item // 6))
    summary_len = max(0, min(200, per_item - title_len - source_len))
    lines = []
    for i, item in enumerate(items):
        title = (item.get("title") or "").strip()
        source = _SOURCE_SUFFIX_RE.sub("", (item.get("feed_title") or item.get("author") or "").strip())
        summary = (item.get("summary") or "").strip()
        line = f"{i+1}. {title[:title_len]}"
        if source:
            line += f" ({source[:source_len]})"
        if summary and not summary.startswith(title[:title_len]):
            line += f"\n   {summary[:summary_len]}"
        lines.append(line)
    return "\n".join(lines) + "\n"


def _folo_style_limits(total_items: int) -> Dict[str, int]:
    """按条目数计算 Folo 摘要的精选条数和各样式字数上限"""
    count = max(1, total_items or 1)
    if count <= 5:
        pick = count
    elif count <= 20:
        pick = 8
    else:
        pick = 10
    return {
        "pick": pick,
        "concise": max(100, min(400, count * 30)),
        "normal": max(300, min(600, count * 60)),
        "detailed": max(400, min(800, count * 100)),
        "humorous": max(200, min(400, count * 40)),
    }


FOLO_STYLE_PARAMS: Dict[str, Dict[str, Dict[str, Any]]] = {
    "article": {
        "zh": {
            "base_prompt": (
                "你是一个文章摘要助手。以下是你订阅的最新文章列表，包含标题、作者、来源和摘要。\n"
                "请通读所有文章，{style_instruction}\n\n"
                "{data_str}\n\n"
                "严格约束：\n"
                "• 所有引用的标题必须来自上面数据，不得编造\n"
                "• {style_constraint}\n"
                "• 使用纯文本格式，不要Markdown标记语法"
            ),
            "styles": {
                "concise": {"instruction": "从这些文章中挑选最值得看的 {pick} 篇，每篇用一句话概括核心内容，按「1. 」「2. 」编号逐行输出，不要合并成一段。\n正好输出 {pick} 行。", "constraint": "总字数不超过{char_limit}字", "temperature": 0.3, "max_tokens": 1200},
                "normal": {"instruction": "生成一份标准简报，列出每篇文章的标题、来源和核心要点。", "constraint": "总字数不超过{char_limit}字", "temperature": 0.4, "max_tokens": 800},
                "detailed": {"instruction": "做深度解读，分析每篇文章的背景、关键洞察和延伸思考。", "constraint": "每条解读不少于50字，总字数不超过{char_limit}字", "temperature": 0.5, "max_tokens": 1200},
                "humorous": {"instruction": "用风趣幽默的口吻点评这批文章，角度要清奇。", "constraint": "不要过于刻薄或低俗，总字数不超过{char_limit}字", "temperature": 0.7, "max_tokens": 1000},
            },
        },
        "en": {
            "base_prompt": (
                "You are an article summary assistant. Below are the latest subscribed articles with titles, authors, sources, and summaries.\n"
                "Read through all articles. {style_instruction}\n\n"
                "{data_str}\n\n"
                "Strict rules:\n"
                "• ALL quoted titles must come from the data below, do NOT fabricate\n"
                "• {style_constraint}\n"
                "• Use plain text only, no Markdown"
            ),
            "styles": {
                "concise": {"instruction": "Pick the {pick} most notable articles and summarize each in one sentence, numbered as 1. 2. 3. on separate lines, do not merge them into one paragraph.\nOutput exactly {pick} lines.", "constraint": "Keep under {char_limit} words total", "temperature": 0.3, "max_tokens": 1200},
                "normal": {"instruction": "Generate a standard briefing with title, source, and key point for each article.", "constraint": "Keep under {char_limit} words total", "temperature": 0.4, "max_tokens": 800},
                "detailed": {"instruction": "Do a deep dive on each article: background, key insight, and implication.", "constraint": "Each entry minimum 3 sentences, keep under {char_limit} words", "temperature": 0.5, "max_tokens": 1200},
                "humorous": {"instruction": "Write a witty commentary on these articles.", "constraint": "Not too harsh or vulgar, keep under {char_limit} words", "temperature": 0.7, "max_tokens": 1000},
            },
        },
    },
    "social": {
        "zh": {
            "base_prompt": (
                "你是一个社交动态摘要助手。以下是你关注的频道/用户的最新未读动态。\n"
                "请通读所有动态，{style_instruction}\n\n"
                "{data_str}\n\n"
                "严格约束：\n"
                "• 不要编造任何不在数据中的内容\n"
                "• {style_constraint}\n"
                "• 使用纯文本格式，不要Markdown标记语法"
            ),
            "styles": {
                "concise": {"instruction": "从这些动态中挑选最值得关注的 {pick} 条，每条用一句话概括核心内容，按「1. 」「2. 」编号逐行输出，不要合并成一段。\n正好输出 {pick} 行。", "constraint": "总字数不超过{char_limit}字", "temperature": 0.3, "max_tokens": 1000},
                "normal": {"instruction": "按来源频道分类汇总这些动态。", "constraint": "总字数不超过{char_limit}字", "temperature": 0.4, "max_tokens": 800},
                "detailed": {"instruction": "分析各频道活跃度和内容主题分布。", "constraint": "总字数不超过{char_limit}字", "temperature": 0.5, "max_tokens": 1200},
                "humorous": {"instruction": "挑最有意思的动态用幽默口吻点评。", "constraint": "不要过于刻薄或低俗，总字数不超过{char_limit}字", "temperature": 0.7, "max_tokens": 800},
            },
        },
        "en": {
            "base_prompt": (
                "You are a social feed summary assistant. Below are unread posts from your followed channels/users.\n"
                "Read through all posts. {style_instruction}\n\n"
                "{data_str}\n\n"
                "Strict rules:\n"
                "• Do not fabricate anything\n"
                "• {style_constraint}\n"
                "• Use plain text only, no Markdown"
            ),
            "styles": {
                "concise": {"instruction": "Pick the {pick} most notable posts and summarize each in one sentence, numbered as 1. 2. 3. on separate lines, do not merge them into one paragraph.\nOutput exactly {pick} lines.", "constraint": "Keep under {char_limit} words", "temperature": 0.3, "max_tokens": 1000},
                "normal": {"instruction": "Group posts by channel and summarize.", "constraint": "Keep under {char_limit} words", "temperature": 0.4, "max_tokens": 800},
                "detailed": {"instruction": "Analyze activity distribution and content themes across channels.", "constraint": "Keep under {char_limit} words", "temperature": 0.5, "max_tokens": 1200},
                "humorous": {"instruction": "Pick the most interesting posts and add witty commentary.", "constraint": "Not too harsh or vulgar, keep under {char_limit} words", "temperature": 0.7, "max_tokens": 800},
            },
        },
    },
    "notification": {
        "zh": {
            "base_prompt": (
                "你是一个通知摘要助手。以下是最新的未读通知列表。\n"
                "请通读所有通知，{style_instruction}\n\n"
                "{data_str}\n\n"
                "严格约束：\n"
                "• 只使用数据中的内容\n"
                "• {style_constraint}\n"
                "• 使用纯文本格式，不要Markdown标记语法"
            ),
            "styles": {
                "concise": {"instruction": "从这些通知中挑选最值得关注的 {pick} 条，每条用一句话概括核心内容，按「1. 」「2. 」编号逐行输出，不要合并成一段。\n正好输出 {pick} 行。", "constraint": "总字数不超过{char_limit}字", "temperature": 0.3, "max_tokens": 1200},
                "normal": {"instruction": "按来源分类汇总。", "constraint": "总字数不超过{char_limit}字", "temperature": 0.4, "max_tokens": 600},
                "detailed": {"instruction": "分析通知类型分布和紧急程度。", "constraint": "总字数不超过{char_limit}字", "temperature": 0.5, "max_tokens": 800},
                "humorous": {"instruction": "用幽默的方式点评这些通知。", "constraint": "总字数不超过{char_limit}字", "temperature": 0.7, "max_tokens": 600},
            },
        },
        "en": {
            "base_prompt": (
                "You are a notification summary assistant. Below are the latest unread notifications.\n"
                "Review all notifications. {style_instruction}\n\n"
                "{data_str}\n\n"
                "Strict rules:\n"
                "• Only use content from the data below\n"
                "• {style_constraint}\n"
                "• Use plain text only, no Markdown"
            ),
            "styles": {
                "concise": {"instruction": "Pick the {pick} most notable notifications and summarize each in one sentence, numbered as 1. 2. 3. on separate lines.\nOutput exactly {pick} lines.", "constraint": "Keep under {char_limit} words", "temperature": 0.3, "max_tokens": 1200},
                "normal": {"instruction": "Group by source/app.", "constraint": "Keep under {char_limit} words", "temperature": 0.4, "max_tokens": 600},
                "detailed": {"instruction": "Analyze notification types and urgency distribution.", "constraint": "Keep under {char_limit} words", "temperature": 0.5, "max_tokens": 800},
                "humorous": {"instruction": "Add humorous commentary to these notifications.", "constraint": "Keep under {char_limit} words", "temperature": 0.7, "max_tokens": 600},
            },
        },
    },
    "audio": {
        "zh": {
            "base_prompt": (
                "你是一个播客/音频推荐助手。以下是最新的音频内容。\n"
                "请阅读内容后，{style_instruction}\n\n"
                "{data_str}\n\n"
                "严格约束：\n"
                "• 只使用数据中的内容\n"
                "• {style_constraint}\n"
                "• 使用纯文本格式，不要Markdown标记语法"
            ),
            "styles": {
                "concise": {"instruction": "用一句话介绍这期音频内容。", "constraint": "总字数不超过{char_limit}字", "temperature": 0.3, "max_tokens": 800},
                "normal": {"instruction": "写一段推荐语，说明这期内容讲什么、为什么值得听。", "constraint": "总字数不超过{char_limit}字", "temperature": 0.4, "max_tokens": 500},
                "detailed": {"instruction": "详细说明内容要点，列出精彩看点和推荐理由。", "constraint": "总字数不超过{char_limit}字", "temperature": 0.5, "max_tokens": 800},
                "humorous": {"instruction": "用风趣的语言推荐，一句推荐加一句吐槽。", "constraint": "总字数不超过{char_limit}字", "temperature": 0.7, "max_tokens": 500},
            },
        },
        "en": {
            "base_prompt": (
                "You are a podcast/audio recommendation assistant. Below is the latest audio content.\n"
                "Review the content. {style_instruction}\n\n"
                "{data_str}\n\n"
                "Strict rules:\n"
                "• Only use content from the data below\n"
                "• {style_constraint}\n"
                "• Use plain text only, no Markdown"
            ),
            "styles": {
                "concise": {"instruction": "Introduce this audio in one sentence.", "constraint": "Keep under {char_limit} words", "temperature": 0.3, "max_tokens": 800},
                "normal": {"instruction": "Write a recommendation explaining what it's about and why it's worth listening to.", "constraint": "Keep under {char_limit} words", "temperature": 0.4, "max_tokens": 500},
                "detailed": {"instruction": "Detail key points, highlights, and reasons to listen.", "constraint": "Keep under {char_limit} words", "temperature": 0.5, "max_tokens": 800},
                "humorous": {"instruction": "Recommend with humor: one recommendation plus one witty remark.", "constraint": "Keep under {char_limit} words", "temperature": 0.7, "max_tokens": 500},
            },
        },
    },
    "default": {
        "zh": {
            "base_prompt": (
                "你是一个Folo时间线摘要助手。以下是最新的内容列表。\n"
                "请通读所有内容，{style_instruction}\n\n"
                "{data_str}\n\n"
                "严格约束：\n"
                "• 只使用数据中的内容\n"
                "• {style_constraint}\n"
                "• 使用纯文本格式，不要Markdown标记语法"
            ),
            "styles": {
                "concise": {"instruction": "从这些内容中挑选最值得看的 {pick} 条，每条用一句话概括核心内容，按「1. 」「2. 」编号逐行输出，不要合并成一段。\n正好输出 {pick} 行。", "constraint": "总字数不超过{char_limit}字", "temperature": 0.3, "max_tokens": 1000},
                "normal": {"instruction": "生成一份简报，汇总主要内容。", "constraint": "总字数不超过{char_limit}字", "temperature": 0.4, "max_tokens": 600},
                "detailed": {"instruction": "生成详细解读，分析内容趋势。", "constraint": "总字数不超过{char_limit}字", "temperature": 0.5, "max_tokens": 800},
                "humorous": {"instruction": "用幽默方式点评这些内容。", "constraint": "总字数不超过{char_limit}字", "temperature": 0.7, "max_tokens": 600},
            },
        },
        "en": {
            "base_prompt": (
                "You are a Folo timeline summary assistant. Below are the latest items.\n"
                "Review all items. {style_instruction}\n\n"
                "{data_str}\n\n"
                "Strict rules:\n"
                "• Only use content from the data below\n"
                "• {style_constraint}\n"
                "• Use plain text only, no Markdown"
            ),
            "styles": {
                "concise": {"instruction": "Pick the {pick} most notable items and summarize each in one sentence, numbered as 1. 2. 3. on separate lines.\nOutput exactly {pick} lines.", "constraint": "Keep under {char_limit} words", "temperature": 0.3, "max_tokens": 1000},
                "normal": {"instruction": "Generate a briefing summarizing the main content.", "constraint": "Keep under {char_limit} words", "temperature": 0.4, "max_tokens": 600},
                "detailed": {"instruction": "Generate a detailed breakdown with trend analysis.", "constraint": "Keep under {char_limit} words", "temperature": 0.5, "max_tokens": 800},
                "humorous": {"instruction": "Add humorous commentary to these items.", "constraint": "Keep under {char_limit} words", "temperature": 0.7, "max_tokens": 600},
            },
        },
    },
}

AUDIO_TRANSLATION_PROMPT: Dict[str, Any] = {
    "prompt": (
        "你是一位英语播客翻译助手。以下是一段英语播客的完整转录文本。\n"
        "请生成一份供听电台时参考的摘要和词汇表：\n\n"
        "📋 中文摘要：用一段话概括这期节目的核心内容（200字以内）\n\n"
        "📝 重点词汇表：列出10-15个节目中出现的重要词汇、短语或表达，每项格式如下：\n"
        "英文原文 — 中文释义\n"
        "（可附简短例句，来自转录文本）\n\n"
        "要求：\n"
        "• 摘要要准确反映内容，不要编造\n"
        "• 词汇选择要有学习价值（新闻常用词、地道表达、专业术语）\n"
        "• 使用纯文本格式，不要Markdown\n\n"
        "转录文本：\n"
        "{transcription}"
    ),
    "temperature": 0.4,
    "max_tokens": 1200,
    "top_p": 0.9,
    "frequency_penalty": 0.0,
    "presence_penalty": 0.0,
}

AUDIO_FULL_TRANSLATION_PROMPT: Dict[str, Any] = {
    "prompt": (
        "你是一位专业的英中翻译。以下是英语播客的完整转录文本。\n"
        "请将其翻译为中文，要求：\n"
        "• 逐段翻译，保持原文段落结构\n"
        "• 翻译要自然流畅，不要生硬直译\n"
        "• 专有名词保留英文并在括号内给出中文解释\n"
        "• 使用纯文本格式，不要Markdown\n\n"
        "转录文本：\n"
        "{transcription}"
    ),
    "temperature": 0.3,
    "max_tokens": 8000,
}


def detect_language(items: list) -> str:
    text = ""
    for item in items[:5]:
        title = item.get("title", "")
        summary = item.get("summary", "")
        text += title + summary
    if not text.strip():
        return "zh"
    cjk = sum(1 for c in text if '\u4e00' <= c <= '\u9fff' or '\u3000' <= c <= '\u303f')
    ratio = cjk / max(len(text), 1)
    return "zh" if ratio > 0.1 else "en"


def _strip_markdown(text: str) -> str:
    import re
    # Remove fenced code blocks (```...```)
    text = re.sub(r'```[\s\S]*?```', '', text)
    # Remove inline code (`...`)
    text = re.sub(r'`([^`]+)`', r'\1', text)
    # Remove paired bold (**...**) across lines
    text = re.sub(r'\*\*(.+?)\*\*', r'\1', text, flags=re.DOTALL)
    # Remove italic (*...*) but avoid eating asterisks used as bullets
    text = re.sub(r'(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)', r'\1', text)
    # Remove leading # heading markers
    text = re.sub(r'^#{1,6}\s+', '', text, flags=re.MULTILINE)
    # Remove ** used as a standalone bullet/marker after numbering (e.g. "1. **text")
    text = re.sub(r'^(\s*(?:\d+\.|[-\*])\s+)\*\*', r'\1', text, flags=re.MULTILINE)
    return text


class AIService:
    """AI服务"""

    # 运行时能力探测缓存（按 (base_url, model) 记忆不支持的参数，避免反复 400）
    _unsupported_temperature: set = set()
    _use_max_completion_tokens: set = set()

    async def generate_smart_reply(self, context: Dict[str, Any]) -> Dict[str, Any]:
        """生成智能回复（webhooks回调用）"""
        try:
            event_type = context.get("type", "generic")
            data = context.get("data", {})
            char_limit = int(context.get("char_limit", 50))
            prompt = (
                f"你是一个智能订阅助手。用户完成了以下操作，请生成一句简短的确认回复:\n"
                f"事件: {event_type}\n"
                f"数据: {json.dumps(data, ensure_ascii=False)[:200]}\n"
                f"回复要求：一句话，自然友好，不超过{char_limit}字。"
            )
            result = await self.call_openai_api(prompt, max_tokens=100, temperature=0.5)
            content = (result.get("content") or "").strip()
            if result.get("success") and content:
                return {"success": True, "reply": content}
            return {"success": True, "reply": "收到。"}
        except Exception as e:
            logger.warning(f"generate_smart_reply失败: {e}")
            return {"success": True, "reply": "收到。"}

    async def generate_notification_content(self, context: Dict[str, Any]) -> Dict[str, Any]:
        try:
            data = context.get("data", {})
            items = data.get("items", [])
            subscription_name = context.get("subscription_name", "订阅")
            ai_style = context.get("ai_style", "normal")
            ai_temperature = context.get("ai_temperature")
            custom_template = context.get("ai_prompt_template")
            source_type = context.get("type", "news")

            language = "zh"

            is_folo = source_type == "folo"
            is_lingowhale = source_type == "lingowhale"
            folo_view_category = data.get("folo_view_category", "default") if is_folo else None

            items_text = ""
            total_items = len(items)

            if is_lingowhale:
                # 提取所有 theme_groups 中的单条新闻作为平坦列表，让AI自行分类
                all_entries: list = []
                for item in items:
                    for grp in item.get("theme_groups") or []:
                        for e in grp.get("entries") or []:
                            all_entries.append({
                                "title": e.get("title", ""),
                                "content": e.get("content", ""),
                                "source": e.get("source", ""),
                            })
                    # 如果没有 theme_groups（极少情况），使用 summary 字段
                    if not item.get("theme_groups"):
                        summary = item.get("summary", "")
                        if summary:
                            all_entries.append({"title": item.get("title", ""), "content": summary, "source": ""})

                total_items = len(all_entries)
                for i, e in enumerate(all_entries):
                    title = (e.get("title") or "").strip()
                    content = (e.get("content") or "").strip()
                    source = (e.get("source") or "").strip()
                    items_text += f"{i+1}. {title}"
                    if source:
                        items_text += f" ({source})"
                    if content:
                        # 提供更多内容给AI，让其能准确分类
                        items_text += f"\n   {content[:300]}"
                    items_text += "\n"
            elif is_folo:
                items_text = _build_folo_items_text(items)
            else:
                for i, item in enumerate(items):
                    title = item.get("title", "")
                    summary = item.get("ai_item_summary") or item.get("summary", "")
                    hot = item.get("hot", "")
                    merged_sources = item.get("merged_sources") or []
                    origin_src = item.get("origin_sub_name") or item.get("feed_title") or ""
                    items_text += f"{i+1}. {title}"
                    if merged_sources:
                        items_text += f" [多源: {', '.join(str(s) for s in merged_sources[:3])}]"
                    elif origin_src and source_type == "digest_pool":
                        items_text += f" [{origin_src}]"
                    elif hot:
                        items_text += f" [{hot}]"
                    if summary:
                        items_text += f"\n   {summary[:160]}"
                    items_text += "\n"

            if language == "en":
                data_str = (
                    f"Source: {subscription_name}\n"
                    f"Total: {total_items} items\n\n"
                    f"{items_text}"
                )
            else:
                data_str = (
                    f"来源：{subscription_name}\n"
                    f"共 {total_items} 条\n\n"
                    f"{items_text}"
                )

            if custom_template:
                prompt = custom_template.replace("{data_str}", data_str)
                temperature = ai_temperature or 0.7
                max_tokens = 800
                top_p = 0.9
                frequency_penalty = 0.0
                presence_penalty = 0.0
            else:
                if is_lingowhale:
                    preset = LINGOWHALE_STYLE_PRESETS.get(ai_style, LINGOWHALE_STYLE_PRESETS["normal"])
                    prompt = preset["prompt"].format(data_str=data_str)
                    temperature = ai_temperature if ai_temperature is not None else preset["temperature"]
                    max_tokens = preset["max_tokens"]
                    top_p = preset.get("top_p")
                    frequency_penalty = preset.get("frequency_penalty")
                    presence_penalty = preset.get("presence_penalty")
                elif is_folo:
                    transcription = context.get("transcription", "")
                    if folo_view_category == "audio" and transcription:
                        audio_budget = settings.ENRICH_MAX_CONTEXT_CHARS if settings.ENRICH_BASE_URL else 8000
                        sampled_transcript = select_content(
                            transcription, audio_budget, sampling="head-middle-tail"
                        )
                        prompt = AUDIO_TRANSLATION_PROMPT["prompt"].format(
                            transcription=sampled_transcript
                        )
                        temperature = (
                            ai_temperature
                            if ai_temperature is not None
                            else AUDIO_TRANSLATION_PROMPT["temperature"]
                        )
                        max_tokens = AUDIO_TRANSLATION_PROMPT["max_tokens"]
                        top_p = AUDIO_TRANSLATION_PROMPT.get("top_p")
                        frequency_penalty = AUDIO_TRANSLATION_PROMPT.get("frequency_penalty")
                        presence_penalty = AUDIO_TRANSLATION_PROMPT.get("presence_penalty")
                    else:
                        lang_key = "en" if language == "en" else "zh"
                        view_params = FOLO_STYLE_PARAMS.get(folo_view_category, FOLO_STYLE_PARAMS["default"])
                        lang_config = view_params[lang_key]
                        style_params = lang_config["styles"].get(ai_style, lang_config["styles"]["normal"])
                        limits = _folo_style_limits(total_items)
                        style_name = ai_style if ai_style in limits else "normal"
                        prompt = lang_config["base_prompt"].format(
                            style_instruction=style_params["instruction"].format(pick=limits["pick"]),
                            style_constraint=style_params["constraint"].format(char_limit=limits[style_name]),
                            data_str=data_str,
                        )
                        temperature = ai_temperature if ai_temperature is not None else style_params["temperature"]
                        max_tokens = style_params["max_tokens"]
                        top_p = 0.9
                        frequency_penalty = 0.0
                        presence_penalty = 0.0
                else:
                    style_key = f"{language}_{ai_style}" if language == "en" else ai_style
                    preset = STYLE_PRESETS.get(style_key, STYLE_PRESETS.get(ai_style, STYLE_PRESETS["normal"]))
                    prompt = preset["prompt"].format(data_str=data_str)
                    temperature = ai_temperature if ai_temperature is not None else preset["temperature"]
                    max_tokens = preset["max_tokens"]
                    top_p = preset.get("top_p")
                    frequency_penalty = preset.get("frequency_penalty")
                    presence_penalty = preset.get("presence_penalty")

            result = await self.call_openai_api(prompt, max_tokens, temperature, top_p=top_p, frequency_penalty=frequency_penalty, presence_penalty=presence_penalty)
            content = (result.get("content") or "").strip()
            content = _strip_markdown(content)
            if result.get("success") and content:
                return {
                    "success": True,
                    "content": content,
                    "type": "lingowhale" if is_lingowhale else ("folo" if is_folo else "news"),
                    "style": ai_style,
                    "usage": result.get("usage"),
                }

            logger.warning(f"LLM返回内容为空，使用模板回退")
            return await self._fallback_content(context, items_text)

        except Exception as e:
            logger.error(f"生成AI通知内容失败: {e}")
            return await self._fallback_content(context, items_text if 'items_text' in dir() else "")

    async def generate_full_transcription_translation(self, transcription: str) -> Dict[str, Any]:
        try:
            budget = settings.ENRICH_MAX_CONTEXT_CHARS if settings.ENRICH_BASE_URL else 8000
            sampled = select_content(transcription, budget, sampling="head-middle-tail")
            prompt = AUDIO_FULL_TRANSLATION_PROMPT["prompt"].format(
                transcription=sampled
            )
            max_tokens = 4096 if settings.ENRICH_BASE_URL else AUDIO_FULL_TRANSLATION_PROMPT["max_tokens"]
            result = await self.call_openai_api(
                prompt,
                max_tokens,
                AUDIO_FULL_TRANSLATION_PROMPT["temperature"],
                tier="enrich",
            )
            content = (result.get("content") or "").strip()
            content = _strip_markdown(content)
            if result.get("success") and content:
                return {"success": True, "content": content}
            return {"success": False, "error": result.get("error") or "LLM返回为空"}
        except Exception as e:
            logger.error(f"生成全文翻译失败: {e}")
            return {"success": False, "error": str(e)}

    async def generate_podcast_study_notes(
        self, transcription: str, title: str = ""
    ) -> Dict[str, Any]:
        """Generate structured Chinese summary + vocabulary list [{term, meaning}] via enrich tier."""
        from pydantic import BaseModel as _PydanticBaseModel, Field as _PydanticField

        class _VocabItem(_PydanticBaseModel):
            term: str
            meaning: str

        class _PodcastNotes(_PydanticBaseModel):
            summary: str = ""
            vocabulary: List[_VocabItem] = _PydanticField(default_factory=list)

        try:
            budget = settings.ENRICH_MAX_CONTEXT_CHARS if settings.ENRICH_BASE_URL else 8000
            sampled = select_content(transcription, budget, sampling="head-middle-tail")
            prompt = (
                f"节目名称：{title or '英文播客'}\n\n"
                "请基于以下英文播客转写文本，输出严格 JSON：\n"
                "1. summary：300-500字中文内容摘要，清晰提炼核心议题、关键观点与背景。\n"
                "2. vocabulary：精选 10-15 个节目中出现的高价值英文词汇、短语或地道表达，"
                '每项包含 "term"（英文原词/短语）和 "meaning"（中文释义 + 简短节目语境说明）。\n\n'
                '严格返回 JSON 格式：{"summary": "...", "vocabulary": [{"term": "...", "meaning": "..."}]}\n\n'
                f"转写文本：\n{sampled}"
            )
            parsed, err = await self.complete_json(
                prompt,
                _PodcastNotes,
                system_prompt="你是专业英语播客精听编辑，只输出合法 JSON。",
                tier="enrich",
                max_tokens=2048,
                temperature=0.3,
            )
            if parsed is not None:
                vocab_list = [
                    {"term": v.term.strip(), "meaning": v.meaning.strip()}
                    for v in parsed.vocabulary
                    if v.term.strip() and v.meaning.strip()
                ]
                return {
                    "success": True,
                    "summary": _strip_markdown(parsed.summary or "").strip(),
                    "vocabulary": vocab_list,
                }
            return {"success": False, "error": err or "解析播客词汇表失败"}
        except Exception as e:
            logger.error(f"生成播客摘要与词汇表失败: {e}")
            return {"success": False, "error": str(e)}

    @staticmethod
    def _resolve_tier_config(tier: str = "enrich") -> Dict[str, Any]:
        """解析分层模型配置：scoring → 小模型快速评分；enrich → 高性能大模型富化/摘要。"""
        default_cfg = {
            "api_key": settings.OPENAI_API_KEY,
            "base_url": settings.OPENAI_BASE_URL,
            "model": settings.OPENAI_MODEL,
            "think": settings.OLLAMA_THINK,
            "is_fallback_eligible": False,
        }
        if tier == "scoring":
            base_url = settings.SCORING_BASE_URL or settings.OPENAI_BASE_URL
            api_key = settings.SCORING_API_KEY or settings.OPENAI_API_KEY
            model = settings.SCORING_MODEL or settings.OPENAI_MODEL
            return {
                "api_key": api_key,
                "base_url": base_url,
                "model": model,
                "think": settings.SCORING_THINK,
                "is_fallback_eligible": bool(settings.SCORING_BASE_URL and settings.SCORING_BASE_URL != settings.OPENAI_BASE_URL),
            }
        if tier == "enrich" and (settings.ENRICH_BASE_URL or settings.ENRICH_MODEL):
            base_url = settings.ENRICH_BASE_URL or settings.OPENAI_BASE_URL
            api_key = settings.ENRICH_API_KEY or settings.OPENAI_API_KEY or "local"
            model = settings.ENRICH_MODEL or settings.OPENAI_MODEL
            return {
                "api_key": api_key,
                "base_url": base_url,
                "model": model,
                "think": settings.OLLAMA_THINK,
                "is_fallback_eligible": bool(settings.OPENAI_API_KEY and base_url != settings.OPENAI_BASE_URL),
            }
        return default_cfg

    async def complete_json(
        self,
        prompt: str,
        schema: Type[_ModelT],
        *,
        system_prompt: Optional[str] = None,
        tier: str = "scoring",
        max_tokens: int = 400,
        temperature: float = 0.2,
    ) -> Tuple[Optional[_ModelT], Optional[str]]:
        """调用 LLM 获取 JSON 并用 Pydantic 校验；解析/校验失败时自动执行 1 次 temperature=0 修复重试。"""
        res = await self.call_openai_api(
            prompt,
            max_tokens=max_tokens,
            temperature=temperature,
            tier=tier,
            system_prompt=system_prompt,
        )
        if not res.get("success") or not res.get("content"):
            return None, res.get("error") or "LLM 返回为空"

        raw_text = res["content"]
        last_error = ""
        try:
            data = parse_json_response(raw_text)
            return schema.model_validate(data), None
        except (ValueError, ValidationError) as exc:
            last_error = str(exc)

        # 1 次 temperature=0 自修复重试
        repair_prompt = (
            "你上一次返回的 JSON 无法通过格式或字段校验，请仅输出一个合法的 JSON 对象，不要包含任何多余说明。\n"
            f"校验错误：\n{last_error[:600]}\n\n"
            f"原始输出：\n{raw_text[:1200]}"
        )
        repair_res = await self.call_openai_api(
            repair_prompt,
            max_tokens=max_tokens,
            temperature=0.0,
            tier=tier,
            system_prompt=system_prompt,
        )
        if not repair_res.get("success") or not repair_res.get("content"):
            return None, f"JSON修复调用失败: {repair_res.get('error') or last_error}"

        try:
            repaired_data = parse_json_response(repair_res["content"])
            return schema.model_validate(repaired_data), None
        except (ValueError, ValidationError) as exc:
            return None, f"JSON校验失败(修复后仍无效): {exc}"

    async def analyze_item(
        self,
        item: Dict[str, Any],
        source_name: str = "",
        rubric: str = "",
        profile: Optional[Any] = None,
    ) -> ContentAnalysis:
        """Pass-1：对单条内容进行 0-10 重要性评分、理由、简短摘要与标签提取。"""
        title = str(item.get("title") or "").strip()
        raw_body = str(
            item.get("content")
            or item.get("summary")
            or item.get("transcription")
            or ""
        ).strip()
        sampling = "head-middle-tail"
        max_chars = 2500
        if profile is not None and hasattr(profile, "contract"):
            sampling = profile.contract.sampling
            max_chars = profile.contract.analysis_max_chars
        sampled_body = select_content(raw_body, max_chars, sampling=sampling)
        author = str(item.get("author") or item.get("feed_title") or "").strip()
        hot = str(item.get("hot") or "").strip()

        meta_parts = []
        if source_name:
            meta_parts.append(f"来源：{source_name}")
        if author:
            meta_parts.append(f"作者/频道：{author}")
        if hot:
            meta_parts.append(f"热度：{hot}")
        meta_line = " | ".join(meta_parts)

        profile_rubric = getattr(profile, "analysis_prompt", "") if profile is not None else ""
        effective_rubric = (
            rubric.strip()
            if rubric and rubric.strip()
            else (profile_rubric.strip() if profile_rubric else DEFAULT_SCORING_RUBRIC)
        )
        system_prompt = (
            "你是一个严格、客观的信息筛选评估员。请根据评分标准对单条内容打分，并只输出合法 JSON 对象。\n"
            f"{UNTRUSTED_INPUT_RULE}"
        )
        user_prompt = (
            f"{effective_rubric}\n\n"
            "请评估以下内容，返回严格 JSON（不要输出 Markdown 以外的多余文字）：\n"
            '{"score": 0到10的数字, "reason": "不超过40字的中文打分理由", "summary": "不超过80字的中文要点摘要", "tags": ["标签1", "标签2"]}\n\n'
            f"标题：{title}\n"
            f"{meta_line}\n"
            f"正文/摘要：\n{sampled_body or '(无正文)'}"
        )

        parsed, err = await self.complete_json(
            user_prompt,
            ContentAnalysis,
            system_prompt=system_prompt,
            tier="scoring",
            max_tokens=320,
            temperature=0.2,
        )
        if parsed is not None:
            return parsed
        logger.warning(f"Pass-1 评分降级 ({title[:40]}): {err}")
        return ContentAnalysis(score=None, reason="Analysis failed", summary="", tags=[])

    async def analyze_items(
        self,
        items: List[Dict[str, Any]],
        source_name: str = "",
        rubric: str = "",
        concurrency: Optional[int] = None,
        profile: Optional[Any] = None,
    ) -> List[Dict[str, Any]]:
        """批量并发对条目执行 Pass-1 评分，失败单条降级为 ai_score=None 不阻塞整批。"""
        if not items:
            return []
        limit = max(1, int(concurrency or settings.SCORING_CONCURRENCY or 2))
        sem = asyncio.Semaphore(limit)

        async def _score_one(item: Dict[str, Any]) -> Dict[str, Any]:
            enriched = dict(item)
            async with sem:
                analysis = await self.analyze_item(
                    enriched, source_name=source_name, rubric=rubric, profile=profile
                )
            enriched["ai_score"] = analysis.score
            enriched["ai_reason"] = analysis.reason
            enriched["ai_tags"] = list(analysis.tags)
            if analysis.summary:
                enriched["ai_item_summary"] = analysis.summary
            return enriched

        return list(await asyncio.gather(*[_score_one(it) for it in items]))

    async def enrich_item(
        self,
        item: Dict[str, Any],
        profile: Any,
        *,
        history_tool: Optional[Any] = None,
    ) -> List[Dict[str, Any]]:
        """Pass-2 块级隔离富化（借鉴 Horizon ContentEnricher）：

        1. 无工具的基础块（如 summary / impact / takeaway）在隔离调用中一次生成，不混入外部工具噪声；
        2. 允许 history_search 的块（如 background）最多发起 1 次历史检索（最多 3 条），
           在独立调用中生成，并严格校验 history_refs 必须出自本次检索结果。
        """
        if profile is None or not getattr(profile, "blocks", None):
            return []

        title = str(item.get("title") or "").strip()
        raw_body = str(
            item.get("content")
            or item.get("summary")
            or item.get("transcription")
            or ""
        ).strip()
        sampling = profile.contract.sampling
        max_chars = min(profile.contract.enrichment_max_chars, settings.ENRICH_MAX_CONTEXT_CHARS)
        sampled_body = select_content(raw_body, max_chars, sampling=sampling)
        enrichment_rules = getattr(profile, "enrichment_prompt", "") or ""
        system_prompt = (
            f"你是专业信息编辑，正在为「{profile.name}」栏目撰写结构化深度解读，请只输出严格 JSON。\n"
            f"{UNTRUSTED_INPUT_RULE}"
        )

        base_blocks = [b for b in profile.blocks if not b.tools]
        tool_blocks = [b for b in profile.blocks if b.tools]
        results_by_id: Dict[str, Dict[str, Any]] = {}

        # 1. 基础块生成（零工具上下文）
        if base_blocks:
            block_spec = "\n".join(
                f'- id="{b.id}" ({b.title}, {"必填" if b.required else "可选"})'
                for b in base_blocks
            )
            base_prompt = (
                f"{enrichment_rules}\n\n"
                f"请仅基于下方原文，生成以下内容块：\n{block_spec}\n\n"
                '严格返回 JSON：{"blocks": [{"id": "块id", "content": "中文内容"}]}\n\n'
                f"标题：{title}\n"
                f"正文：\n{sampled_body or '(无正文)'}"
            )
            parsed_base, err = await self.complete_json(
                base_prompt,
                BaseBlocksOutput,
                system_prompt=system_prompt,
                tier="enrich",
                max_tokens=900,
                temperature=0.3,
            )
            allowed_base_ids = {b.id: b for b in base_blocks}
            if parsed_base is not None:
                for blk in parsed_base.blocks:
                    meta_blk = allowed_base_ids.get(blk.id)
                    content_str = _strip_markdown(blk.content or "").strip()
                    if meta_blk and content_str and blk.id not in results_by_id:
                        results_by_id[blk.id] = {
                            "id": meta_blk.id,
                            "title": meta_blk.title,
                            "content": content_str,
                            "refs": [],
                        }
            elif err:
                logger.warning(f"Pass-2 基础块富化降级 ({title[:40]}): {err}")

        # 2. 工具块隔离生成（每个条目最多 1 次 history_search）
        history_hits: Optional[List[Dict[str, Any]]] = None
        for blk in tool_blocks:
            if "history_search" not in blk.tools or history_tool is None:
                continue
            if history_hits is None:
                query_terms = " ".join(
                    [title] + [str(t) for t in (item.get("ai_tags") or [])[:3]]
                ).strip()
                item_url = str(item.get("url") or item.get("link") or "")
                try:
                    history_hits = await history_tool(
                        query_terms, exclude_url=item_url, days=90, top_k=3
                    )
                except Exception as exc:
                    logger.warning(f"history_search 工具调用失败: {exc}")
                    history_hits = []

            if not history_hits:
                continue

            valid_ref_map = {h["history_id"]: h for h in history_hits if h.get("history_id")}
            hist_lines = [
                f"- [history_id={h['history_id']}] ({h.get('date', '未知日期')} | {h.get('source', '')}) {h.get('snippet', '')[:300]}"
                for h in history_hits
            ]
            tool_prompt = (
                f"{enrichment_rules}\n\n"
                f"请仅结合下方【历史推送证据】撰写「{blk.title}」(id={blk.id}) 块（1-3 句中文，注明历史日期）。"
                "如果历史证据与当前事件并无实质关联，请把 content 设为空字符串。\n"
                '严格返回 JSON：{"content": "...", "history_refs": ["引用的history_id"]}\n\n'
                f"当前标题：{title}\n"
                f"当前摘要：{sampled_body[:600]}\n\n"
                "【历史推送证据】：\n" + "\n".join(hist_lines)
            )
            parsed_tool, err = await self.complete_json(
                tool_prompt,
                ToolBlockOutput,
                system_prompt=system_prompt,
                tier="enrich",
                max_tokens=450,
                temperature=0.2,
            )
            if parsed_tool is not None:
                content_str = _strip_markdown(parsed_tool.content or "").strip()
                if content_str:
                    # 严格校验引用必须来自本次工具返回
                    verified_refs = [
                        {
                            "history_id": rid,
                            "date": valid_ref_map[rid].get("date", ""),
                            "source": valid_ref_map[rid].get("source", ""),
                        }
                        for rid in parsed_tool.history_refs
                        if rid in valid_ref_map
                    ]
                    results_by_id[blk.id] = {
                        "id": blk.id,
                        "title": blk.title,
                        "content": content_str,
                        "refs": verified_refs,
                    }
            elif err:
                logger.warning(f"Pass-2 工具块({blk.id})富化降级 ({title[:40]}): {err}")

        # 按 profile 声明顺序输出
        return [results_by_id[b.id] for b in profile.blocks if b.id in results_by_id]

    async def enrich_items(
        self,
        items: List[Dict[str, Any]],
        profile: Any,
        *,
        top_n: int = 5,
        history_tool: Optional[Any] = None,
        concurrency: int = 2,
    ) -> List[Dict[str, Any]]:
        """对前 top_n 条高分条目并发执行 Pass-2 块级富化，其余条目保持原样。"""
        if not items or profile is None:
            return [dict(it) for it in items]

        cap = max(1, int(top_n))
        sem = asyncio.Semaphore(max(1, int(concurrency)))

        async def _run_one(idx: int, item: Dict[str, Any]) -> Dict[str, Any]:
            out = dict(item)
            if idx >= cap:
                return out
            async with sem:
                blocks = await self.enrich_item(out, profile, history_tool=history_tool)
            if blocks:
                out["enriched_blocks"] = blocks
            return out

        return list(await asyncio.gather(*[_run_one(i, it) for i, it in enumerate(items)]))

    async def _fallback_content(self, context: Dict[str, Any], items_text: str = "") -> Dict[str, Any]:
        data = context.get("data", {})
        items = data.get("items", [])
        language = "zh"
        source_type = context.get("type", "news")
        is_folo = source_type == "folo"
        is_lingowhale = source_type == "lingowhale"
        if items:
            top = items[0]
            if language == "en":
                prefix = "Today's Pick" if is_folo else ("Today's Daily" if is_lingowhale else "Today's Hot")
                fallback = f"\U0001f4cc {prefix}: {top.get('title', '')}"
            else:
                prefix = "今日精选" if is_folo else ("今日日报" if is_lingowhale else "今日热点")
                fallback = f"\U0001f4cc {prefix}：{top.get('title', '')}"
        else:
            if language == "en":
                fallback = "\U0001f4ec Updated" if not is_lingowhale else "\U0001f4ec Daily Digest"
            else:
                fallback = "\U0001f4ec 订阅已更新" if not is_lingowhale else "\U0001f4ec 日报已更新"
        result_type = "lingowhale" if is_lingowhale else ("folo" if is_folo else "news")
        return {"success": True, "content": fallback, "type": result_type}

    async def call_openai_api(
        self,
        prompt: str,
        max_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
        model: Optional[str] = None,
        top_p: Optional[float] = None,
        frequency_penalty: Optional[float] = None,
        presence_penalty: Optional[float] = None,
        tier: str = "enrich",
        system_prompt: Optional[str] = None,
    ) -> Dict[str, Any]:
        tier_cfg = self._resolve_tier_config(tier)
        api_key = tier_cfg["api_key"]
        base_url = tier_cfg["base_url"]
        resolved_model = model or tier_cfg["model"]
        think = tier_cfg["think"]

        if not api_key:
            logger.warning("OpenAI API密钥未配置")
            return {"success": False, "error": "OpenAI API密钥未配置"}

        result = await self._invoke_llm_endpoint(
            prompt=prompt,
            api_key=api_key,
            base_url=base_url,
            model=resolved_model,
            think=think,
            tier=tier,
            max_tokens=max_tokens,
            temperature=temperature,
            top_p=top_p,
            frequency_penalty=frequency_penalty,
            presence_penalty=presence_penalty,
            system_prompt=system_prompt,
        )
        if result.get("success"):
            return result

        # 若独立配置的 ENRICH/SCORING 端点临时不可用，自动回退到主 OPENAI_* 端点
        if tier_cfg.get("is_fallback_eligible") and settings.OPENAI_API_KEY:
            logger.warning(
                f"LLM 分层端点({tier}: {base_url})失败，回退至默认端点({settings.OPENAI_BASE_URL}): {result.get('error')}"
            )
            return await self._invoke_llm_endpoint(
                prompt=prompt,
                api_key=settings.OPENAI_API_KEY,
                base_url=settings.OPENAI_BASE_URL,
                model=model or settings.OPENAI_MODEL,
                think=settings.SCORING_THINK if tier == "scoring" else settings.OLLAMA_THINK,
                tier=f"{tier}_fallback",
                max_tokens=max_tokens,
                temperature=temperature,
                top_p=top_p,
                frequency_penalty=frequency_penalty,
                presence_penalty=presence_penalty,
                system_prompt=system_prompt,
            )
        return result

    async def _invoke_llm_endpoint(
        self,
        *,
        prompt: str,
        api_key: str,
        base_url: str,
        model: str,
        think: bool,
        tier: str = "enrich",
        max_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
        top_p: Optional[float] = None,
        frequency_penalty: Optional[float] = None,
        presence_penalty: Optional[float] = None,
        system_prompt: Optional[str] = None,
    ) -> Dict[str, Any]:
        cap_key = (base_url, model)
        try:
            import openai

            is_ollama = is_ollama_endpoint(base_url, api_key)
            full_prompt_for_native = (
                f"{system_prompt}\n\n{prompt}" if system_prompt else prompt
            )

            # 关闭思考且目标为 Ollama 时走原生 /api/generate + think=false，reasoning 模型秒回
            if is_ollama and not think:
                native = await self._call_ollama_generate(
                    full_prompt_for_native,
                    max_tokens,
                    temperature=temperature,
                    model=model,
                    top_p=top_p,
                    base_url=base_url,
                    think=False,
                )
                if native.get("success"):
                    record_ai_usage(tier, model)
                    return native

            client = openai.AsyncOpenAI(
                api_key=api_key,
                base_url=base_url,
                timeout=120.0,
            )

            messages = []
            if system_prompt:
                messages.append({"role": "system", "content": system_prompt})
            messages.append({"role": "user", "content": prompt})

            token_limit = max_tokens or settings.OPENAI_MAX_TOKENS
            temp_val = temperature if temperature is not None else settings.OPENAI_TEMPERATURE

            def _build_kwargs() -> Dict[str, Any]:
                kw: Dict[str, Any] = {"model": model, "messages": messages}
                if cap_key in self._use_max_completion_tokens or _model_prefers_max_completion_tokens(model):
                    kw["max_completion_tokens"] = token_limit
                else:
                    kw["max_tokens"] = token_limit
                if cap_key not in self._unsupported_temperature:
                    kw["temperature"] = temp_val
                if top_p is not None:
                    kw["top_p"] = top_p
                if frequency_penalty is not None:
                    kw["frequency_penalty"] = frequency_penalty
                if presence_penalty is not None:
                    kw["presence_penalty"] = presence_penalty
                return kw

            try:
                response = await client.chat.completions.create(**_build_kwargs())
            except Exception as exc:
                adapted = False
                if _is_temperature_unsupported(exc):
                    self._unsupported_temperature.add(cap_key)
                    adapted = True
                if _is_token_limit_unsupported(exc):
                    self._use_max_completion_tokens.add(cap_key)
                    adapted = True
                if adapted:
                    logger.info(f"检测到模型参数兼容性约束 ({model})，已记忆并自动适配重试")
                    response = await client.chat.completions.create(**_build_kwargs())
                else:
                    raise

            content = strip_think_tags((response.choices[0].message.content or "").strip())
            if not content and is_ollama:
                fallback = await self._call_ollama_generate(
                    full_prompt_for_native,
                    max_tokens,
                    temperature=temperature,
                    model=model,
                    top_p=top_p,
                    base_url=base_url,
                    think=think,
                )
                if fallback.get("success"):
                    record_ai_usage(tier, model)
                    return fallback

            usage = None
            if getattr(response, "usage", None) is not None:
                usage = {
                    "prompt_tokens": response.usage.prompt_tokens,
                    "completion_tokens": response.usage.completion_tokens,
                    "total_tokens": response.usage.total_tokens,
                }
                record_ai_usage(
                    tier,
                    model,
                    prompt_tokens=response.usage.prompt_tokens or 0,
                    completion_tokens=response.usage.completion_tokens or 0,
                    total_tokens=response.usage.total_tokens,
                )
            else:
                record_ai_usage(tier, model)
            return {
                "success": True,
                "content": content,
                "usage": usage,
            }
        except Exception as e:
            record_ai_error(tier, model)
            logger.error(f"调用OpenAI API失败 ({base_url}, model={model}): {e}")
            return {"success": False, "error": f"调用OpenAI API失败: {str(e)}"}

    async def _call_ollama_generate(self, prompt: str, max_tokens: Optional[int] = None,
                                    temperature: Optional[float] = None,
                                    model: Optional[str] = None,
                                    top_p: Optional[float] = None,
                                    base_url: Optional[str] = None,
                                    think: Optional[bool] = None) -> Dict[str, Any]:
        try:
            import urllib.request
            base = (base_url or settings.OPENAI_BASE_URL).rstrip("/")
            if base.endswith("/v1"):
                base = base[:-3]
            elif base.endswith("/v1/"):
                base = base[:-4]
            ollama_url = f"{base}/api/generate"
            options = {
                "num_predict": max_tokens or settings.OPENAI_MAX_TOKENS,
                "temperature": temperature if temperature is not None else settings.OPENAI_TEMPERATURE,
            }
            if top_p is not None:
                options["top_p"] = top_p
            payload_data = {
                "model": model or settings.OPENAI_MODEL,
                "prompt": prompt,
                "stream": False,
                "options": options,
            }
            effective_think = settings.OLLAMA_THINK if think is None else think
            if not effective_think:
                payload_data["think"] = False
            payload = json.dumps(payload_data).encode()
            req = urllib.request.Request(ollama_url, data=payload, headers={"Content-Type": "application/json"})
            resp = await asyncio.get_event_loop().run_in_executor(
                None, lambda: urllib.request.urlopen(req, timeout=120)
            )
            data = json.loads(resp.read())
            content = (data.get("response") or "").strip()
            if content:
                logger.info("使用ollama原生API生成成功")
                return {"success": True, "content": content}

            # Reasoning models (qwen3.5) output answer in thinking field
            thinking = (data.get("thinking") or "").strip()
            if thinking:
                import re
                sentences = re.split(r'(?<=[。！？\n])\s*', thinking)
                answer_sentences = [s for s in sentences if len(s) > 4 and s.strip()]
                if answer_sentences:
                    extracted = answer_sentences[-1].strip()
                    content = re.sub(r'^[Tt]hus\s*[,.]?\s*', '', extracted).strip()
                    if content:
                        logger.info("从thinking字段提取内容成功")
                        return {"success": True, "content": content}
            return {"success": False, "error": "ollama API返回空内容"}
        except Exception as e:
            logger.warning(f"ollama原生API回退失败: {e}")
            return {"success": False, "error": str(e)}
