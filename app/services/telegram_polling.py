import asyncio
import json
import logging
from typing import Any, Dict, List, Optional

import aiohttp

from app.core.config import settings
from app.core.redis_client import redis_client
from app.services.ai_service import AIService
from app.services.notification_service import NotificationService
from app.services.rag_service import rag_service

logger = logging.getLogger(__name__)

STYLE_CYCLE = ["normal", "humorous", "detailed", "concise"]


class TelegramPolling:
    """Telegram Bot 轮询服务——处理Inline按钮回调"""

    def __init__(self):
        self.bot_token = settings.TELEGRAM_BOT_TOKEN
        self.chat_id = settings.TELEGRAM_CHAT_ID
        self.ai_service = AIService()
        self.notification_service = NotificationService()
        self._running = False
        self._offset = 0
        self._session: Optional[aiohttp.ClientSession] = None

    async def start(self):
        if not self.bot_token:
            logger.info("Telegram未配置，跳过轮询")
            return
        self._session = aiohttp.ClientSession()
        self._running = True
        logger.info("Telegram轮询服务已启动")
        asyncio.ensure_future(self._poll_loop())

    async def stop(self):
        self._running = False
        if self._session:
            await self._session.close()

    async def _poll_loop(self):
        while self._running:
            try:
                await self._poll_once()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.warning(f"Telegram轮询异常: {e}")
                await asyncio.sleep(5)

    async def _poll_once(self):
        url = f"https://api.telegram.org/bot{self.bot_token}/getUpdates"
        params = {
            "offset": self._offset,
            "timeout": 30,
            "allowed_updates": json.dumps(["callback_query"]),
        }
        async with self._session.get(url, params=params, timeout=35, proxy=settings.PROXY_URL) as resp:
            result = await resp.json()
            if not result.get("ok"):
                return
            for update in result.get("result", []):
                self._offset = update["update_id"] + 1
                await self._handle_update(update)

    async def _handle_update(self, update: Dict[str, Any]):
        cq = update.get("callback_query")
        if not cq:
            return
        cq_id = cq["id"]
        data = cq.get("data", "")
        msg = cq.get("message", {})
        chat_id = msg.get("chat", {}).get("id", self.chat_id)
        message_id = msg.get("message_id")

        try:
            action, *args = data.split(":", 2)
            if action == "change_style":
                await self._handle_change_style(cq_id, chat_id, message_id, *args)
            elif action == "show_images":
                await self._handle_show_images(cq_id, chat_id, message_id, *args)
            else:
                await self._answer_callback(cq_id, "未知操作")
        except Exception as e:
            logger.warning(f"处理callback失败: {e}")
            await self._answer_callback(cq_id, "处理失败")

    async def _handle_change_style(self, cq_id: str, chat_id: str, message_id: int, sub_id: str = "", current_style: str = ""):
        """换风格：用下一种风格重新生成并编辑当前消息"""
        await self._answer_callback(cq_id, "正在生成新风格...")

        if not sub_id:
            sub_id = (await self._get_last_sub_id()) or ""

        # 获取上次历史记录并重新生成
        history_ids = await redis_client.get_history_ids(subscription_id=sub_id, limit=1)
        if not history_ids:
            await self._send_message(chat_id, "没有找到历史记录，无法重新生成。")
            return

        raw = await redis_client.get_history_item(history_ids[0])
        if not raw:
            await self._send_message(chat_id, "历史记录读取失败。")
            return

        # 选择下一种风格
        idx = STYLE_CYCLE.index(current_style) + 1 if current_style in STYLE_CYCLE else 0
        if idx >= len(STYLE_CYCLE):
            idx = 0
        new_style = STYLE_CYCLE[idx]

        # 用新风格重新生成AI摘要
        items = raw.get("items", [])
        source = raw.get("source", "资讯")
        items_text = ""
        for i, item in enumerate(items[:10]):
            title = item.get("title", "")
            hot = item.get("hot", "")
            summary = item.get("summary", "")
            items_text += f"{i+1}. {title}"
            if hot:
                items_text += f" [{hot}]"
            if summary:
                items_text += f"   背景：{summary[:120]}"
            items_text += "\n"

        context = {
            "data": {"items": items, "source": source},
            "subscription_name": source,
            "ai_style": new_style,
        }
        ai_result = await self.ai_service.generate_notification_content(context)
        ai_summary = ai_result.get("content", "") if ai_result.get("success") else ""

        telegraph_url = raw.get("telegraph_url", "")
        lines = [f"\U0001f504 <b>{source}</b>（{new_style}风格）"]
        if ai_summary:
            lines.append(f"\n{ai_summary}")
        if telegraph_url:
            lines.append(f"\n\U0001f517 <a href=\"{telegraph_url}\">\u67e5\u770b\u5168\u6587\u8be6\u60c5</a>")
        text = "\n".join(lines)

        markup = self._build_keyboard(sub_id, new_style)
        url = f"https://api.telegram.org/bot{self.bot_token}/editMessageText"
        async with self._session.post(url, json={
            "chat_id": chat_id,
            "message_id": message_id,
            "text": text[:4096],
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
            "reply_markup": markup,
        }, timeout=15, proxy=settings.PROXY_URL) as resp:
            result = await resp.json()
            if result.get("ok"):
                logger.info(f"换风格成功 new_style={new_style} msg_id={message_id}")
            else:
                logger.warning(f"换风格失败: {result}")

    async def _handle_show_images(self, cq_id: str, chat_id: str, message_id: int, sub_id: str = ""):
        await self._answer_callback(cq_id, "\u6b63\u5728\u52a0\u8f7d\u56fe\u7247...")

        if not sub_id:
            sub_id = (await self._get_last_sub_id()) or ""

        history_ids = await redis_client.get_history_ids(subscription_id=sub_id, limit=1)
        if not history_ids:
            await self._answer_callback(cq_id, "\u672a\u627e\u5230\u5386\u53f2\u8bb0\u5f55")
            await self._send_message(chat_id, "\u6ca1\u6709\u627e\u5230\u5386\u53f2\u8bb0\u5f55\u3002")
            return

        raw = await redis_client.get_history_item(history_ids[0])
        if not raw:
            await self._answer_callback(cq_id, "\u8bfb\u53d6\u5931\u8d25")
            return

        items = raw.get("items", [])
        media: List[Dict] = []
        for i, item in enumerate(items):
            image = item.get("image", "")
            if not image:
                continue
            title = item.get("title", "")
            hot = item.get("hot", "")
            url = item.get("url", "")
            caption = f"<b>{i+1}. {title[:100]}</b>"
            if hot:
                caption += f"\n<code>{hot}</code>"
            if url:
                caption += f"\n<a href=\"{url}\">\u67e5\u770b\u8be6\u60c5</a>"
            media.append({
                "type": "photo",
                "media": image,
                "caption": caption[:1024],
                "parse_mode": "HTML",
            })
            if len(media) >= 10:
                break

        if not media:
            await self._send_message(chat_id, "\u6682\u65e0\u56fe\u7247\u53ef\u663e\u793a")
            return

        url = f"https://api.telegram.org/bot{self.bot_token}/sendMediaGroup"
        try:
            async with self._session.post(url, json={
                "chat_id": chat_id,
                "media": media,
                "reply_to_message_id": message_id,
            }, timeout=30, proxy=settings.PROXY_URL) as resp:
                result = await resp.json()
                if result.get("ok"):
                    logger.info(f"\u76f8\u518c\u7ec4\u53d1\u9001\u6210\u529f msg_id={result['result'][0]['message_id']}: {sub_id}")
                    await self._answer_callback(cq_id, f"\u5df2\u53d1\u9001 {len(media)} \u5f20\u56fe\u7247")
                else:
                    logger.error(f"\u76f8\u518c\u7ec4\u53d1\u9001\u5931\u8d25 {sub_id}: {result}")
                    await self._answer_callback(cq_id, "\u53d1\u9001\u5931\u8d25")
        except Exception as e:
            logger.error(f"\u76f8\u518c\u7ec4\u8bf7\u6c42\u5931\u8d25: {e}")
            await self._answer_callback(cq_id, "\u53d1\u9001\u5931\u8d25")

    async def _send_message(self, chat_id: str, text: str, sub_id: str = "",
                            source: str = "", telegraph_url: str = "",
                            style: str = "normal"):
        """发送带按钮的Telegram消息"""
        markup = self._build_keyboard(sub_id, style)
        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        async with self._session.post(url, json={
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
            "reply_markup": markup,
        }, timeout=15, proxy=settings.PROXY_URL) as resp:
            result = await resp.json()
            if result.get("ok"):
                logger.info(f"轮询发送成功 msg_id={result['result']['message_id']}")
            else:
                logger.warning(f"轮询发送失败: {result}")

    def _build_keyboard(self, sub_id: str, style: str = "normal") -> Dict:
        """构建Inline键盘"""
        buttons = []
        if sub_id:
            buttons.append([
                {"text": "🔄 换风格", "callback_data": f"change_style:{sub_id}:{style}"},
                {"text": "🖼 查看图片", "callback_data": f"show_images:{sub_id}"},
            ])
        return {"inline_keyboard": buttons}

    async def _answer_callback(self, cq_id: str, text: str = ""):
        """回复callback query（显示提示）"""
        url = f"https://api.telegram.org/bot{self.bot_token}/answerCallbackQuery"
        async with self._session.post(url, json={
            "callback_query_id": cq_id,
            "text": text,
            "show_alert": False,
        }, timeout=10, proxy=settings.PROXY_URL) as resp:
            await resp.json()

    async def _get_last_sub_id(self) -> Optional[str]:
        """获取最近有推送的订阅ID"""
        ids = await redis_client.get_history_ids(limit=1)
        if ids:
            raw = await redis_client.get_history_item(ids[0])
            if raw:
                return raw.get("subscription_id")
        return None
