import aiohttp
import asyncio
import logging
import uuid
from typing import Dict, Any, Optional
from datetime import datetime
import json

from app.core.config import settings
from app.core.redis_client import redis_client
from app.services.ai_service import _strip_markdown
from app.services.rag_service import rag_service

logger = logging.getLogger(__name__)


class NotificationService:
    async def send_notification(self, notification_data: Dict[str, Any]) -> Dict[str, Any]:
        try:
            notification_type = notification_data.get("type", "webhook")
            if notification_type == "telegram":
                result = await self._send_telegram_notification(notification_data)
                if result.get("success"):
                    await self._save_history(notification_data, result)
                return result
            elif notification_type == "webhook":
                return await self._send_webhook_notification(notification_data)
            elif notification_type == "email":
                return await self._send_email_notification(notification_data)
            elif notification_type == "sms":
                return await self._send_sms_notification(notification_data)
            else:
                logger.warning(f"未知的通知类型: {notification_type}")
                return {"success": False, "error": f"未知的通知类型: {notification_type}"}
        except (Exception, asyncio.CancelledError) as e:
            logger.error(f"发送通知失败: {e}")
            return {"success": False, "error": f"发送通知失败: {str(e)}"}

    async def _save_history(self, notification_data: Dict[str, Any], send_result: Dict[str, Any]):
        try:
            sub_data = notification_data.get("data", {})
            items = sub_data.get("items", [])
            msg_ids = send_result.get("message_ids", [])
            record = {
                "id": str(uuid.uuid4()),
                "subscription_id": notification_data.get("subscription_id", ""),
                "subscription_name": sub_data.get("source", ""),
                "source": sub_data.get("source", ""),
                "ai_style": notification_data.get("ai_style", "normal"),
                "ai_summary": sub_data.get("ai_summary", ""),
                "items": items,
                "items_count": len(items),
                "telegraph_url": send_result.get("telegraph_url"),
                "telegram_message_ids": msg_ids,
                "created_at": datetime.now().isoformat(),
            }
            await redis_client.save_history(record)
            asyncio.ensure_future(rag_service.add_to_index(record))
        except Exception as e:
            logger.warning(f"保存历史记录失败: {e}")

    async def _send_telegram_notification(self, data: Dict[str, Any]) -> Dict[str, Any]:
        bot_token = settings.TELEGRAM_BOT_TOKEN
        chat_id = settings.TELEGRAM_CHAT_ID
        if not bot_token or not chat_id:
            return {"success": False, "error": "Telegram未配置"}

        try:
            sub_data = data.get("data", {})
            ai_summary = sub_data.get("ai_summary", "")
            source = sub_data.get("source", "\u77e5\u4e4e\u70ed\u699c")
            total = sub_data.get("total", 0)
            items = sub_data.get("items", [])
            sub_id = data.get("subscription_id", "")

            if not items:
                result = await self._call_telegram_api(
                    {"chat_id": chat_id, "text": "\u6682\u65e0\u6570\u636e", "parse_mode": "HTML"},
                    bot_token, sub_id,
                )
                return {**result, "message_ids": [result.get("message_id")] if result.get("success") else [], "telegraph_url": None}

            telegram_style = data.get("ai_style", "normal")
            telegraph_url = await self._create_telegraph_page(items, source, ai_summary)

            result1 = await self._send_summary_text(chat_id, bot_token, sub_id, source, total, ai_summary, telegraph_url, telegram_style)

            ok = result1.get("success") or False
            msg_ids = []
            if result1.get("message_id"):
                msg_ids.append(result1["message_id"])
            return {
                "success": ok,
                "text_result": result1,
                "message_ids": msg_ids,
                "telegraph_url": telegraph_url,
            }
        except (Exception, asyncio.CancelledError) as e:
            logger.warning(f"Telegram\u901a\u77e5\u53d1\u9001\u5f02\u5e38: {e}")
            return {"success": False, "error": f"Telegram\u901a\u77e5\u53d1\u9001\u5931\u8d25: {str(e)}", "message_ids": [], "telegraph_url": None}

    async def _send_summary_text(self, chat_id: str, bot_token: str, sub_id: str, source: str, total: int, ai_summary: str, telegraph_url: str, style: str = "normal") -> dict:
        ai_summary = _strip_markdown(ai_summary)
        header = f"\U0001f4ec <b>{source}</b>"
        footer_lines = [f"\U0001f4ca <b>{total}</b> \u6761\u70ed\u95e8\u8bdd\u9898"]
        if telegraph_url:
            footer_lines.append(f"\U0001f517 <a href=\"{telegraph_url}\">\u67e5\u770b\u5168\u6587\u8be6\u60c5</a>")
        footer = "\n".join(footer_lines)

        lines = [header]
        if ai_summary:
            lines.append(f"\n{ai_summary}")
        lines.append(f"\n{footer}")
        text = "\n".join(lines)

        # Smart truncation: keep footer intact when text exceeds Telegram's 4096 limit
        if len(text) > 4096:
            overhead = len(header) + len(footer) + 2  # +2 for \n separators
            max_summary_len = 4096 - overhead - 10  # 10-char safety buffer
            if max_summary_len > 50:
                ai_summary = ai_summary[:max_summary_len]
                lines = [header, f"\n{ai_summary}", f"\n{footer}"]
                text = "\n".join(lines)
            else:
                text = text[:4096]  # fallback: hard truncate

        markup = self._build_inline_keyboard(sub_id, style)
        return await self._call_telegram_api(
            {"chat_id": chat_id, "text": text[:4096], "parse_mode": "HTML", "disable_web_page_preview": True, "reply_markup": markup},
            bot_token, sub_id,
        )

    async def _send_media_group(self, chat_id: str, bot_token: str, sub_id: str, items: list) -> dict:
        media = []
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
            return {"success": False, "error": "\u65e0\u56fe\u7247\u53ef\u53d1\u9001"}

        url = f"https://api.telegram.org/bot{bot_token}/sendMediaGroup"
        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(url, json={"chat_id": chat_id, "media": media}, timeout=30, proxy=settings.PROXY_URL) as resp:
                    result = await resp.json()
                    if result.get("ok"):
                        logger.info(f"Telegram\u76f8\u518c\u7ec4\u53d1\u9001\u6210\u529f msg_id={result['result'][0]['message_id']}: {sub_id}")
                        return {"success": True, "count": len(media)}
                    logger.error(f"Telegram\u76f8\u518c\u7ec4\u53d1\u9001\u5931\u8d25 {sub_id}: {result}")
                    return {"success": False, "error": str(result)}
        except Exception as e:
            logger.error(f"Telegram\u76f8\u518c\u7ec4\u8bf7\u6c42\u5931\u8d25: {e}")
            return {"success": False, "error": str(e)}

    def _build_inline_keyboard(self, sub_id: str, style: str = "normal") -> dict:
        buttons = []
        if sub_id:
            buttons.append([
                {"text": "\U0001f504 \u6362\u98ce\u683c", "callback_data": f"change_style:{sub_id}:{style}"},
                {"text": "\U0001f5bc \u67e5\u770b\u56fe\u7247", "callback_data": f"show_images:{sub_id}"},
            ])
        return {"inline_keyboard": buttons}

    async def _call_telegram_api(self, payload: dict, bot_token: str, sub_id: str = "") -> dict:
        try:
            url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
            async with aiohttp.ClientSession() as session:
                async with session.post(url, json=payload, timeout=15, proxy=settings.PROXY_URL) as resp:
                    result = await resp.json()
                    if result.get("ok"):
                        msg_id = result["result"]["message_id"]
                        logger.info(f"Telegram\u53d1\u9001\u6210\u529f msg_id={msg_id}: {sub_id}")
                        return {"success": True, "message_id": msg_id}
                    logger.error(f"Telegram\u53d1\u9001\u5931\u8d25 {sub_id}: {result}")
                    return {"success": False, "error": str(result)}
        except (Exception, asyncio.CancelledError) as e:
            logger.warning(f"Telegram API\u8bf7\u6c42\u5f02\u5e38: {e}")
            return {"success": False, "error": str(e)}

    async def _create_telegraph_page(self, items: list, source: str, ai_summary: str = "") -> str:
        try:
            async with aiohttp.ClientSession() as session:
                acct_resp = await session.post(
                    "https://api.telegra.ph/createAccount",
                    json={"short_name": "AI_SubAssistant", "author_name": "AI\u8ba2\u9605\u52a9\u624b"},
                    timeout=10,
                    proxy=settings.PROXY_URL,
                )
                acct = await acct_resp.json()
                if not acct.get("ok"):
                    logger.warning(f"\u521b\u5efaTelegraph\u8d26\u53f7\u5931\u8d25: {acct}")
                    return ""
                token = acct["result"]["access_token"]

                nodes = []
                if ai_summary:
                    nodes.append({"tag": "blockquote", "children": [ai_summary]})
                    nodes.append({"tag": "hr"})

                for i, item in enumerate(items):
                    title = item.get("title", "")
                    hot = item.get("hot", "")
                    url = item.get("url", "")
                    summary = item.get("summary", "")
                    image = item.get("image", "")
                    nodes.append({
                        "tag": "h3",
                        "children": [f"{i+1}. {title}"],
                    })
                    if hot:
                        nodes.append({
                            "tag": "p",
                            "children": [{"tag": "b", "children": ["\u70ed\u5ea6: "]}, hot],
                        })
                    if image:
                        nodes.append({
                            "tag": "img",
                            "attrs": {"src": image},
                        })
                    if summary:
                        nodes.append({"tag": "p", "children": [summary]})
                    if url:
                        nodes.append({
                            "tag": "p",
                            "children": [{"tag": "a", "attrs": {"href": url}, "children": ["\u67e5\u770b\u8be6\u60c5"]}],
                        })
                    nodes.append({"tag": "hr"})

                page_resp = await session.post(
                    "https://api.telegra.ph/createPage",
                    json={
                        "access_token": token,
                        "title": f"{source} - {len(items)}\u6761\u70ed\u95e8",
                        "author_name": "AI\u8ba2\u9605\u52a9\u624b",
                        "content": json.dumps(nodes, ensure_ascii=False),
                    },
                    timeout=15,
                    proxy=settings.PROXY_URL,
                )
                page = await page_resp.json()
                if page.get("ok"):
                    page_url = page["result"]["url"]
                    logger.info(f"Telegraph\u9875\u9762\u521b\u5efa\u6210\u529f: {page_url}")
                    return page_url
                logger.warning(f"Telegraph\u521b\u5efa\u5931\u8d25: {page}")
                return ""
        except (Exception, asyncio.CancelledError) as e:
            logger.warning(f"Telegraph\u5f02\u5e38: {e}")
            return ""

    async def _send_webhook_notification(self, data: Dict[str, Any]) -> Dict[str, Any]:
        webhook_url = data.get("webhook_url") or settings.DEFAULT_WEBHOOK_URL
        if not webhook_url:
            return {"success": False, "error": "Webhook URL未配置"}
        try:
            async with aiohttp.ClientSession() as session:
                payload = {
                    "subscription_id": data.get("subscription_id"),
                    "event_type": data.get("type", "notification"),
                    "data": data.get("data", {}),
                    "timestamp": data.get("timestamp"),
                    "metadata": data.get("metadata", {}),
                }
                async with session.post(webhook_url, json=payload, timeout=aiohttp.ClientTimeout(total=settings.WEBHOOK_TIMEOUT)) as response:
                    if response.status == 200:
                        logger.info(f"Webhook通知发送成功: {data.get('subscription_id')}")
                        return {"success": True, "message": "Webhook通知发送成功", "status_code": response.status}
                    logger.error(f"Webhook通知发送失败: {response.status}")
                    return {"success": False, "error": f"Webhook通知发送失败: HTTP {response.status}", "status_code": response.status}
        except aiohttp.ClientError as e:
            logger.error(f"Webhook请求失败: {e}")
            return {"success": False, "error": f"Webhook请求失败: {str(e)}"}
        except asyncio.TimeoutError:
            logger.error(f"Webhook请求超时: {settings.WEBHOOK_TIMEOUT}秒")
            return {"success": False, "error": "Webhook请求超时"}

    async def _send_email_notification(self, data: Dict[str, Any]) -> Dict[str, Any]:
        logger.warning(f"邮件通知未实现: {data.get('subscription_id')}")
        return {"success": False, "error": "邮件通知尚未实现，请使用telegram或webhook方式"}

    async def _send_sms_notification(self, data: Dict[str, Any]) -> Dict[str, Any]:
        logger.warning(f"短信通知未实现: {data.get('subscription_id')}")
        return {"success": False, "error": "短信通知尚未实现，请使用telegram或webhook方式"}
