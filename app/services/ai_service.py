import asyncio
import logging
from typing import Dict, Any, Optional
import json

from app.core.config import settings

logger = logging.getLogger(__name__)

STYLE_PRESETS: Dict[str, Dict[str, Any]] = {
    "concise": {
        "prompt": (
            "你是一个智能新闻助手。根据以下新闻数据生成一份极简热点速览。\n"
            "格式要求：\n"
            "📌 一句话概括（10字以内）\n"
            "🔥 最热：标题（热度）\n"
            "💡 再看：标题（热度）\n"
            "直接输出，不要多余文字。\n\n"
            "{data_str}"
        ),
        "temperature": 0.3,
        "max_tokens": 300,
    },
    "normal": {
        "prompt": (
            "你是一个智能新闻助手。根据以下新闻数据生成今日热点速览。\n"
            "要求：\n"
            "1. 一句整体概括（15字以内）\n"
            "2. 最热门话题简评\n"
            "3. 值得关注的话题\n"
            "语言自然，有条理。\n\n"
            "{data_str}"
        ),
        "temperature": 0.7,
        "max_tokens": 500,
    },
    "detailed": {
        "prompt": (
            "你是一个深度新闻分析师。根据以下数据生成详细的热点分析。\n"
            "要求：\n"
            "1. 今日热点整体趋势\n"
            "2. Top 3 话题的深度解读（含背景和影响）\n"
            "3. 其他值得关注的话题\n"
            "每点不少于30字，信息量丰富。\n\n"
            "{data_str}"
        ),
        "temperature": 0.8,
        "max_tokens": 1000,
    },
    "humorous": {
        "prompt": (
            "你是一个幽默的新闻评论员。用风趣的语言总结以下热点。\n"
            "要求：\n"
            "1. 一句犀利的整体吐槽\n"
            "2. 最热话题的精辟点评\n"
            "3. 值得关注的话题的趣味解读\n"
            "语言生动有趣，适当使用网络用语。\n\n"
            "{data_str}"
        ),
        "temperature": 0.9,
        "max_tokens": 600,
    },
    "en_concise": {
        "prompt": (
            "You are a smart news assistant. Generate a minimal quick-scan of today's headlines.\n"
            "Format:\n"
            "📌 One-line summary (under 10 words)\n"
            "🔥 Hottest: title (heat)\n"
            "💡 Also watch: title (heat)\n"
            "Output directly, no extra text.\n\n"
            "{data_str}"
        ),
        "temperature": 0.3,
        "max_tokens": 300,
    },
    "en_normal": {
        "prompt": (
            "You are a smart news assistant. Generate a concise daily briefing from the data below.\n"
            "Requirements:\n"
            "1. One overall summary sentence\n"
            "2. Brief comment on the hottest topic\n"
            "3. Other topics worth watching\n"
            "Natural language, well-structured.\n\n"
            "{data_str}"
        ),
        "temperature": 0.7,
        "max_tokens": 500,
    },
    "en_detailed": {
        "prompt": (
            "You are a deep news analyst. Generate a detailed analysis from the data below.\n"
            "Requirements:\n"
            "1. Overall trend of today's hot topics\n"
            "2. Deep dive into top 3 topics (background and impact)\n"
            "3. Other notable topics\n"
            "Each point at least 3 sentences. Rich in information.\n\n"
            "{data_str}"
        ),
        "temperature": 0.8,
        "max_tokens": 1000,
    },
    "en_humorous": {
        "prompt": (
            "You are a witty news commentator. Summarize today's hot topics with humor.\n"
            "Requirements:\n"
            "1. One sharp overall roast\n"
            "2. Savage点评 on the hottest topic\n"
            "3. Fun take on other notable topics\n"
            "Lively, funny, use internet slang appropriately.\n\n"
            "{data_str}"
        ),
        "temperature": 0.9,
        "max_tokens": 600,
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
                msg = response.choices[0].message
                reasoning = getattr(msg, "reasoning", None) or ""
                if reasoning:
                    import re
                    sentences = re.split(r'(?<=[。！？\n])\s*', reasoning)
                    answer_sentences = [s for s in sentences if len(s) > 4 and s.strip()]
                    if answer_sentences:
                        extracted = answer_sentences[-1].strip()
                        content = re.sub(r'^[Tt]hus\s*\.?\s*', '', extracted).strip()

            if not content:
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
            return {"success": False, "error": "ollama API返回空内容"}
        except Exception as e:
            logger.warning(f"ollama原生API回退失败: {e}")
            return {"success": False, "error": str(e)}
