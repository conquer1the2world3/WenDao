import asyncio
import logging
from typing import Dict, Any, Optional
import json

from app.core.config import settings

logger = logging.getLogger(__name__)

STYLE_PRESETS: Dict[str, Dict[str, Any]] = {
    "concise": {
        "prompt": (
            "你是一个新闻摘要助手。以下是由AI自动抓取的知乎热榜话题列表。\n"
            "请通读所有话题，然后生成一份极简速览，格式严格如下：\n"
            "\n"
            "📌 一句话趋势：用一句话概括今天的热点整体走向（15字内）\n"
            "🔥 最热：「标题」（热度值）—— 直接引用列表中热度最高的话题\n"
            "👀 再看：「标题」（热度值）—— 引用另一个值得关注的话题\n"
            "\n"
            "严格约束：\n"
            "• 所有引用的标题必须直接来自上面数据列表，不得编造\n"
            "• 如果列表中没有内容，直接输出「暂无数据」\n"
            "• 总字数不超过100字\n"
            "• 直接输出结果，不要多余的开场白或解释\n"
            "• 请使用纯文本格式，不要使用Markdown标记语法\n\n"
            "{data_str}"
        ),
        "temperature": 0.3,
        "max_tokens": 600,
    },
    "normal": {
        "prompt": (
            "你是一个新闻简报助手。以下是由AI自动抓取的知乎热榜话题列表，包含标题、热度值和摘要。\n"
            "请通读所有话题，按照以下格式生成一份日报简报：\n"
            "\n"
            "📋 今日概览：用2-3句话总结今天的热点趋势。涵盖主要话题方向和热度分布，直接参考标题和热度值。\n"
            "\n"
            "📊 热度排行（Top 3）：\n"
            "1. 「标题」— 热度值\n"
            "   简评：结合热度值和摘要写一句话点评\n"
            "2. 「标题」— 热度值\n"
            "   简评：结合热度值和摘要写一句话点评\n"
            "3. 「标题」— 热度值\n"
            "   简评：结合热度值和摘要写一句话点评\n"
            "\n"
            "💡 一句话点评：对整个热点局势的简短看法\n"
            "\n"
            "严格约束：\n"
            "• 所有引用的标题必须直接来自上面数据列表，不得编造\n"
            "• 简评必须结合数据中的热度值和内容摘要撰写\n"
            "• 不要编造任何事实或背景信息\n"
            "• 请使用纯文本格式，不要使用Markdown标记语法\n"
            "• 总字数不超过300字\n\n"
            "{data_str}"
        ),
        "temperature": 0.4,
        "max_tokens": 800,
    },
    "detailed": {
        "prompt": (
            "你是一个深度新闻分析助手。以下是由AI自动抓取的知乎热榜话题列表，包含标题、热度值、摘要和链接。\n"
            "请通读所有话题，按照以下要求生成一份深度分析：\n"
            "\n"
            "📈 趋势概览：用一段话（100字左右）分析今日热点的整体分布趋势。提到主要涉及的领域、话题之间的关联性。\n"
            "\n"
            "🔍 Top 3 深度解读：\n"
            "\n"
            "1. 「标题」\n"
            "   热度：热度值\n"
            "   背景：基于摘要简要说明这是什么话题\n"
            "   分析：为什么这个话题会火？反映了什么趋势？\n"
            "   影响：这个话题可能带来什么后续影响？\n"
            "\n"
            "2. 「标题」\n"
            "   同上格式\n"
            "\n"
            "3. 「标题」\n"
            "   同上格式\n"
            "\n"
            "📌 其他关注：用1-3条一句话列出其他值得留意的话题\n"
            "\n"
            "严格约束：\n"
            "• 所有引用的标题必须直接来自上面数据列表，不得编造\n"
            "• 背景/分析/影响必须基于数据中的摘要和标题推断，不要编造不在数据中的事实\n"
            "• 每条深度解读不少于60字\n"
            "• 请使用纯文本格式，不要使用Markdown标记语法\n"
            "• 总字数不超过800字\n\n"
            "{data_str}"
        ),
        "temperature": 0.5,
        "max_tokens": 1400,
    },
    "humorous": {
        "prompt": (
            "你是一个幽默的新闻评论员。以下是由AI自动抓取的知乎热榜话题列表。\n"
            "请通读所有话题，用风趣的语言写一段热点吐槽：\n"
            "\n"
            "😏 今日槽点：一句犀利的整体吐槽（30字内）\n"
            "\n"
            "🔥 热评时间：\n"
            "\n"
            "1. 「标题」（热度值）\n"
            "   趣味点评：一句角度清奇的调侃或犀利点评\n"
            "\n"
            "2. 「标题」（热度值）\n"
            "   趣味点评：同上\n"
            "\n"
            "3. 「标题」（热度值）\n"
            "   趣味点评：同上\n"
            "\n"
            "👀 顺便一提：用一句话轻松带过其他话题\n"
            "\n"
            "严格约束：\n"
            "• 所有引用的标题必须直接来自上面数据列表，不得编造\n"
            "• 点评要基于实际的内容，但可以用戏谑的角度\n"
            "• 不要过于刻薄或低俗\n"
            "• 请使用纯文本格式，不要使用Markdown标记语法\n"
            "• 总字数不超过400字\n\n"
            "{data_str}"
        ),
        "temperature": 0.7,
        "max_tokens": 1200,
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
        "max_tokens": 600,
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
    },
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
    # Remove bold (**...**)
    text = re.sub(r'\*\*(.+?)\*\*', r'\1', text)
    # Remove italic (*...*) but avoid eating asterisks used as bullets
    text = re.sub(r'(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)', r'\1', text)
    # Remove leading # heading markers
    text = re.sub(r'^#{1,6}\s+', '', text, flags=re.MULTILINE)
    return text


class AIService:
    """AI服务"""

    async def generate_smart_reply(self, context: Dict[str, Any]) -> Dict[str, Any]:
        """生成智能回复（webhooks回调用）"""
        try:
            event_type = context.get("type", "generic")
            data = context.get("data", {})
            prompt = (
                f"你是一个智能订阅助手。用户完成了以下操作，请生成一句简短的确认回复:\n"
                f"事件: {event_type}\n"
                f"数据: {json.dumps(data, ensure_ascii=False)[:200]}\n"
                f"回复要求：一句话，自然友好，不超过30字。"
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

            language = context.get("language") or detect_language(items)

            items_text = ""
            for i, item in enumerate(items[:10]):
                title = item.get("title", "")
                hot = item.get("hot", "")
                summary = item.get("summary", "")
                items_text += f"{i+1}. {title}"
                if hot:
                    items_text += f" [{hot}]"
                if summary:
                    items_text += f"\n   {summary[:120]}"
                items_text += "\n"

            if language == "en":
                data_str = (
                    f"Source: {subscription_name}\n"
                    f"Total: {len(items)} items\n\n"
                    f"{items_text}"
                )
            else:
                data_str = (
                    f"来源：{subscription_name}\n"
                    f"共 {len(items)} 条\n\n"
                    f"{items_text}"
                )

            if custom_template:
                prompt = custom_template.replace("{data_str}", data_str)
                temperature = ai_temperature or 0.7
                max_tokens = 800
            else:
                style_key = f"{language}_{ai_style}" if language == "en" else ai_style
                preset = STYLE_PRESETS.get(style_key, STYLE_PRESETS.get(ai_style, STYLE_PRESETS["normal"]))
                prompt = preset["prompt"].format(data_str=data_str)
                temperature = ai_temperature if ai_temperature is not None else preset["temperature"]
                max_tokens = preset["max_tokens"]

            result = await self.call_openai_api(prompt, max_tokens, temperature)
            content = (result.get("content") or "").strip()
            content = _strip_markdown(content)
            if result.get("success") and content:
                return {
                    "success": True,
                    "content": content,
                    "type": "news",
                    "style": ai_style,
                    "usage": result.get("usage"),
                }

            logger.warning(f"LLM返回内容为空，使用模板回退")
            return await self._fallback_content(context, items_text)

        except Exception as e:
            logger.error(f"生成AI通知内容失败: {e}")
            return await self._fallback_content(context, items_text if 'items_text' in dir() else "")

    async def _fallback_content(self, context: Dict[str, Any], items_text: str = "") -> Dict[str, Any]:
        data = context.get("data", {})
        items = data.get("items", [])
        language = context.get("language") or detect_language(items)
        if items:
            top = items[0]
            if language == "en":
                fallback = f"\U0001f4cc Today's Hot: {top.get('title', '')}"
            else:
                fallback = f"\U0001f4cc \u4eca\u65e5\u70ed\u70b9\uff1a{top.get('title', '')}"
        else:
            fallback = "\U0001f4ec Updated" if language == "en" else "\U0001f4ec \u8ba2\u9605\u5df2\u66f4\u65b0"
        return {"success": True, "content": fallback, "type": "news"}

    async def call_openai_api(self, prompt: str, max_tokens: Optional[int] = None, temperature: Optional[float] = None) -> Dict[str, Any]:
        if not settings.OPENAI_API_KEY:
            logger.warning("OpenAI API密钥未配置")
            return {"success": False, "error": "OpenAI API密钥未配置"}

        try:
            import openai
            client = openai.AsyncOpenAI(
                api_key=settings.OPENAI_API_KEY,
                base_url=settings.OPENAI_BASE_URL,
                timeout=120.0,
            )

            response = await client.chat.completions.create(
                model=settings.OPENAI_MODEL,
                messages=[{"role": "user", "content": prompt}],
                max_tokens=max_tokens or settings.OPENAI_MAX_TOKENS,
                temperature=temperature if temperature is not None else settings.OPENAI_TEMPERATURE,
            )

            content = (response.choices[0].message.content or "").strip()
            if not content:
                # For reasoning models (like qwen3.5 via Ollama) that output thinking in
                # reasoning field and leave content empty, skip extraction and use generate API
                fallback = await self._call_ollama_generate(prompt, max_tokens)
                if fallback.get("success"):
                    return fallback

            return {
                "success": True,
                "content": content,
                "usage": {
                    "prompt_tokens": response.usage.prompt_tokens,
                    "completion_tokens": response.usage.completion_tokens,
                    "total_tokens": response.usage.total_tokens,
                },
            }
        except Exception as e:
            logger.error(f"调用OpenAI API失败: {e}")
            return {"success": False, "error": f"调用OpenAI API失败: {str(e)}"}

    async def _call_ollama_generate(self, prompt: str, max_tokens: Optional[int] = None) -> Dict[str, Any]:
        try:
            import urllib.request
            base = settings.OPENAI_BASE_URL.rstrip("/")
            if base.endswith("/v1"):
                base = base[:-3]
            elif base.endswith("/v1/"):
                base = base[:-4]
            ollama_url = f"{base}/api/generate"
            payload = json.dumps({
                "model": settings.OPENAI_MODEL,
                "prompt": prompt,
                "stream": False,
                "options": {
                    "num_predict": max_tokens or settings.OPENAI_MAX_TOKENS,
                    "temperature": settings.OPENAI_TEMPERATURE,
                },
            }).encode()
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
