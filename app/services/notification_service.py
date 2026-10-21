import aiohttp
import asyncio
import logging
import uuid
from typing import Dict, Any, Optional
from datetime import datetime
import json

from app.core.config import settings
from app.core.redis_client import redis_client, ttl_until_midnight
from app.services.ai_service import _strip_markdown
from app.services.rag_service import rag_service
from app.services.content_fetcher import mark_folo_read

logger = logging.getLogger(__name__)

TELEGRAPH_CONTENT_LIMIT = 60 * 1024
TELEGRAPH_NAV_RESERVE = 1024


def _build_audio_message_text(source: str, ai_summary: str, telegraph_url: str) -> str:
    ai_summary = _strip_markdown(ai_summary)
    header = f"\U0001f3a7 <b>{source}</b>"
    footer_lines = []
    if telegraph_url:
        footer_lines.append(f"\U0001f517 <a href=\"{telegraph_url}\">\u67e5\u770b\u7ffb\u8bd1\u8be6\u60c5</a>")
    footer = "\n".join(footer_lines)
    lines = [header]
    if ai_summary:
        lines.append(f"\n{ai_summary}")
    if footer:
        lines.append(f"\n{footer}")
    text = "\n".join(lines)
    if len(text) > 4096:
        overhead = len(header) + len(footer) + 2
        max_summary_len = 4096 - overhead - 10
        if max_summary_len > 50:
            ai_summary = ai_summary[:max_summary_len]
            lines = [header, f"\n{ai_summary}"]
            if footer:
                lines.append(f"\n{footer}")
            text = "\n".join(lines)
        else:
            text = text[:4096]
    return text


def _build_folo_message_text(source: str, total: int, ai_summary: str, telegraph_url: str) -> str:
    ai_summary = _strip_markdown(ai_summary)
    header = f"\U0001f4ec <b>{source}</b>"
    if total > 0:
        footer_lines = [f"\U0001f4e8 <b>{total}</b> \u6761\u5185\u5bb9"]
    else:
        footer_lines = ["\U0001f4ed \u6682\u65e0\u66f4\u65b0"]
    if telegraph_url:
        footer_lines.append(f"\U0001f517 <a href=\"{telegraph_url}\">\u67e5\u770b\u5168\u6587\u8be6\u60c5</a>")
    footer = "\n".join(footer_lines)
    lines = [header]
    if ai_summary:
        lines.append(f"\n{ai_summary}")
    lines.append(f"\n{footer}")
    text = "\n".join(lines)
    if len(text) > 4096:
        overhead = len(header) + len(footer) + 2
        max_summary_len = 4096 - overhead - 10
        if max_summary_len > 50:
            ai_summary = ai_summary[:max_summary_len]
            lines = [header, f"\n{ai_summary}", f"\n{footer}"]
            text = "\n".join(lines)
        else:
            text = text[:4096]
    return text


def _build_failure_message_text(
    source: str,
    sub_type: str,
    failure_reason: str,
    error_detail: str,
    retry_count: int,
    timestamp: str = None
) -> str:
    """构建失败通知消息文本"""
    from datetime import datetime
    
    if timestamp is None:
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    
    reason_map = {
        "max_retries_exceeded": "达到最大重试次数",
        "exception": "处理异常",
        "cancelled": "处理被取消",
        "stale_processing": "处理超时(卡住恢复)",
    }
    reason_text = reason_map.get(failure_reason, failure_reason)
    
    header = "🔴 <b>订阅处理失败</b>"
    lines = [
        header,
        f"\n📌 <b>订阅</b>: {source}",
        f"\n📂 <b>类型</b>: {sub_type}",
        f"\n❌ <b>失败原因</b>: {reason_map.get(failure_reason, failure_reason)}",
        f"\n🔢 <b>重试次数</b>: {retry_count}",
        f"\n🕐 <b>时间</b>: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
    ]
    
    if error_detail:
        error_short = error_detail[:200] + ("..." if len(error_detail) > 200 else "")
        lines.append(f"\n📝 <b>错误详情</b>: <code>{error_short}</code>")
    
    lines.append(f"\n⚠️ 请检查订阅配置或稍后重试")
    
    text = "\n".join(lines)
    if len(text) > 4096:
        text = text[:4093] + "..."
    return text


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
                "type": sub_data.get("type") or notification_data.get("subscription_type", "news"),
                "ai_style": notification_data.get("ai_style", "normal"),
                "ai_summary": sub_data.get("ai_summary", ""),
                "skip_ai": bool(sub_data.get("skip_ai", False)),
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
            is_folo = sub_data.get("folo_view_category") is not None
            is_audio = sub_data.get("folo_view_category") == "audio"

            if not items:
                result = await self._call_telegram_api(
                    {"chat_id": chat_id, "text": "\u6682\u65e0\u6570\u636e", "parse_mode": "HTML"},
                    bot_token, sub_id,
                )
                return {**result, "message_ids": [result.get("message_id")] if result.get("success") else [], "telegraph_url": None}

            telegram_style = data.get("ai_style", "normal")
            source_type = sub_data.get("source_type", "")
            telegraph_url = await self._create_telegraph_page(items, source, ai_summary, is_folo=is_folo, is_audio=is_audio, source_type=source_type)

            result1 = await self._send_summary_text(chat_id, bot_token, sub_id, source, total, ai_summary, telegraph_url, telegram_style, is_folo=is_folo, is_audio=is_audio)

            ok = result1.get("success") or False
            msg_ids = []
            if result1.get("message_id"):
                msg_ids.append(result1["message_id"])

            # 初始推送成功后写入AI风格缓存，换风格时直接从Redis读
            if ok and ai_summary and sub_id:
                style_key = f"cache:ai:{sub_id}:{telegram_style}"
                await redis_client.set_cache(style_key, {
                    "content": ai_summary,
                    "telegraph_url": telegraph_url,
                }, ttl_until_midnight())

            # Folo: 存储条目ID用于撤销已读 + 自动标记为已读
            if ok and is_folo and sub_id and msg_ids:
                entry_ids = [item.get("entry_id") for item in items if item.get("entry_id")]
                if entry_ids:
                    push_key = f"folo:push:{sub_id}:{msg_ids[0]}"
                    titles = []
                    for item in items:
                        if item.get("entry_id"):
                            titles.append(item.get("title", ""))
                    await redis_client.set_cache(push_key, {
                        "entry_ids": entry_ids,
                        "titles": titles,
                        "view_category": sub_data.get("folo_view_category"),
                    }, ttl_until_midnight())
                    asyncio.ensure_future(mark_folo_read(entry_ids))

            if ok and is_folo and sub_id and msg_ids:
                folo_next_cursor = sub_data.get("folo_next_cursor")
                if folo_next_cursor is not None:
                    folo_view = sub_data.get("folo_view")
                    folo_view_category = sub_data.get("folo_view_category", "default")
                    config = data.get("config", {})
                    folo_token = config.get("folo_token") or ""
                    source_name = sub_data.get("source", "")
                    ai_style = data.get("ai_style", "normal")
                    custom_page_num = data.get("custom_page_num")

                    state_key = f"folo:page:{sub_id}:{msg_ids[0]}:state"
                    if custom_page_num is not None:
                        current_page_num = custom_page_num
                    else:
                        existing = await redis_client.get_cache(state_key)
                        if existing:
                            current_page_num = existing.get("page_num", 0) + 1
                        else:
                            current_page_num = 1

                    page_cache_key = f"folo:page:{sub_id}:{msg_ids[0]}:{current_page_num}"
                    await redis_client.set_cache(page_cache_key, {
                        "items": items,
                        "ai_summary": ai_summary,
                        "telegraph_url": telegraph_url,
                        "cursor": folo_next_cursor,
                    }, ttl_until_midnight())

                    await redis_client.set_cache(state_key, {
                        "page_num": current_page_num,
                        "next_cursor": folo_next_cursor,
                        "view": folo_view,
                        "view_category": folo_view_category,
                        "ai_style": ai_style,
                        "name": source_name,
                        "folo_token": folo_token,
                    }, ttl_until_midnight())

                    marker_key = f"folo:page:{sub_id}:{msg_ids[0]}"
                    await redis_client.set_cache(marker_key, {"page_num": current_page_num}, ttl_until_midnight())

                    next_markup = self._build_inline_keyboard(sub_id, telegram_style, is_folo=True, page_identifier=str(msg_ids[0]))
                    await self._edit_message_keyboard(chat_id, bot_token, sub_id, msg_ids[0], next_markup)

            return {
                "success": ok,
                "text_result": result1,
                "message_ids": msg_ids,
                "telegraph_url": telegraph_url,
            }
        except (Exception, asyncio.CancelledError) as e:
            logger.warning(f"Telegram\u901a\u77e5\u53d1\u9001\u5f02\u5e38: {e}")
            return {"success": False, "error": f"Telegram\u901a\u77e5\u53d1\u9001\u5931\u8d25: {str(e)}", "message_ids": [], "telegraph_url": None}

    async def _send_summary_text(self, chat_id: str, bot_token: str, sub_id: str, source: str, total: int, ai_summary: str, telegraph_url: str, style: str = "normal", is_folo: bool = False, is_audio: bool = False) -> dict:
        is_reminder = False
        if is_audio:
            text = _build_audio_message_text(source, ai_summary, telegraph_url)
        elif is_folo:
            text = _build_folo_message_text(source, total, ai_summary, telegraph_url)
        else:
            ai_summary = _strip_markdown(ai_summary)
            header = f"\U0001f4ec <b>{source}</b>"
            is_reminder = "\u63d0\u9192" in source
            if is_reminder:
                footer_lines = [f"\U0001f514 <b>{total}</b> \u6761\u63d0\u9192"]
            else:
                footer_lines = [f"\U0001f4ca <b>{total}</b> \u6761\u70ed\u95e8\u8bdd\u9898"]
            if telegraph_url:
                footer_lines.append(f"\U0001f517 <a href=\"{telegraph_url}\">\u67e5\u770b\u5168\u6587\u8be6\u60c5</a>")
            footer = "\n".join(footer_lines)
            lines = [header]
            if ai_summary:
                lines.append(f"\n{ai_summary}")
            lines.append(f"\n{footer}")
            text = "\n".join(lines)
            if len(text) > 4096:
                overhead = len(header) + len(footer) + 2
                max_summary_len = 4096 - overhead - 10
                if max_summary_len > 50:
                    ai_summary = ai_summary[:max_summary_len]
                    lines = [header, f"\n{ai_summary}", f"\n{footer}"]
                    text = "\n".join(lines)
                else:
                    text = text[:4096]

        markup = self._build_inline_keyboard(sub_id, style, is_folo=is_folo)
        if is_reminder:
            markup = {"inline_keyboard": []}
        return await self._call_telegram_api(
            {"chat_id": chat_id, "text": text[:4096], "parse_mode": "HTML", "disable_web_page_preview": True, "reply_markup": markup},
            bot_token, sub_id,
        )

    def _build_inline_keyboard(self, sub_id: str, style: str = "normal", is_folo: bool = False, page_identifier: str = "") -> dict:
        buttons = []
        if sub_id:
            buttons.append([
                {"text": "\U0001f504 \u6362\u98ce\u683c", "callback_data": f"change_style:{sub_id}:{style}"},
            ])
            if is_folo:
                folo_buttons = []
                if page_identifier:
                    folo_buttons.append(
                        {"text": "\u23ed\ufe0f \u4e0b\u4e00\u9875", "callback_data": f"next_page:{sub_id}:{page_identifier}"},
                    )
                folo_buttons.append(
                    {"text": "\u21a9\ufe0f \u64a4\u9500\u5df2\u8bfb", "callback_data": f"undo_read:{sub_id}"},
                )
                buttons.append(folo_buttons)
        return {"inline_keyboard": buttons}

    async def _call_telegram_api(self, payload: dict, bot_token: str, sub_id: str = "") -> dict:
        try:
            url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
            conn = aiohttp.TCPConnector(force_close=True)
            async with aiohttp.ClientSession(connector=conn) as session:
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

    async def _edit_message_keyboard(self, chat_id: str, bot_token: str, sub_id: str, message_id: int, reply_markup: dict) -> dict:
        try:
            url = f"https://api.telegram.org/bot{bot_token}/editMessageReplyMarkup"
            conn = aiohttp.TCPConnector(force_close=True)
            async with aiohttp.ClientSession(connector=conn) as session:
                async with session.post(url, json={
                    "chat_id": chat_id,
                    "message_id": message_id,
                    "reply_markup": reply_markup,
                }, timeout=15, proxy=settings.PROXY_URL) as resp:
                    result = await resp.json()
                    if result.get("ok"):
                        logger.info(f"Telegram\u952e\u76d8\u7f16\u8f91\u6210\u529f msg_id={message_id}: {sub_id}")
                        return {"success": True}
                    logger.error(f"Telegram\u952e\u76d8\u7f16\u8f91\u5931\u8d25 {sub_id}: {result}")
                    return {"success": False, "error": str(result)}
        except (Exception, asyncio.CancelledError) as e:
            logger.warning(f"Telegram\u952e\u76d8\u7f16\u8f91\u5f02\u5e38: {e}")
            return {"success": False, "error": str(e)}

    def _build_content_item_nodes(self, items: list, is_folo: bool,
                                  summary_cap: Optional[int] = None,
                                  start_index: int = 0) -> list:
        nodes = []
        max_items = min(len(items), 50)
        for i, item in enumerate(items[:max_items]):
            title = item.get("title", "")
            hot = item.get("hot", "")
            url = item.get("url", "")
            summary = item.get("summary", "")
            image = item.get("image", "")
            author = item.get("author", "")
            feed_title = item.get("feed_title", "")
            nodes.append({
                "tag": "h3",
                "children": [f"{start_index + i + 1}. {title}"],
            })
            if is_folo:
                if author or feed_title:
                    source_parts = [p for p in (author, feed_title) if p]
                    nodes.append({
                        "tag": "p",
                        "children": [{"tag": "b", "children": ["\u6765\u6e90: "]}, " \u2014 ".join(source_parts)],
                    })
            elif hot:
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
                text = summary if summary_cap is None else summary[:summary_cap]
                nodes.append({"tag": "p", "children": [text]})
            if url:
                nodes.append({
                    "tag": "p",
                    "children": [{"tag": "a", "attrs": {"href": url}, "children": ["\u67e5\u770b\u8be6\u60c5"]}],
                })
            nodes.append({"tag": "hr"})
        return nodes

    def _fit_telegraph_size(self, nodes: list, rebuild) -> list:
        """Telegraph 页面内容上限 64KB，超了就把正文按二分法压缩到能放下为止"""
        if len(json.dumps(nodes, ensure_ascii=False).encode("utf-8")) <= TELEGRAPH_CONTENT_LIMIT:
            return nodes
        lo, hi, best = 0, 60000, None
        while lo <= hi:
            mid = (lo + hi) // 2
            candidate = rebuild(mid)
            if len(json.dumps(candidate, ensure_ascii=False).encode("utf-8")) <= TELEGRAPH_CONTENT_LIMIT:
                best = candidate
                lo = mid + 1
            else:
                hi = mid - 1
        if best is None:
            logger.warning("Telegraph 内容超限且压缩后仍放不下，仅保留标题")
            return rebuild(0)
        logger.info("Telegraph 内容超限，正文已压缩")
        return best

    def _split_content_pages(self, items: list, is_folo: bool, prefix: list) -> list:
        """按 Telegraph 单页 64KB 上限把条目切成多页，正文保持完整"""
        budget = TELEGRAPH_CONTENT_LIMIT - TELEGRAPH_NAV_RESERVE
        pages: list = []
        current: list = list(prefix)

        def _size(nodes: list) -> int:
            return len(json.dumps(nodes, ensure_ascii=False).encode("utf-8"))

        for idx, item in enumerate(items[:50]):
            item_nodes = self._build_content_item_nodes([item], is_folo, start_index=idx)
            if _size(current + item_nodes) > budget and len(current) > len(prefix):
                pages.append(current)
                current = list(prefix)
            if _size(current + item_nodes) > budget:
                compressed = self._fit_telegraph_size(
                    current + item_nodes,
                    lambda cap: current + self._build_content_item_nodes(
                        [item], is_folo, summary_cap=cap, start_index=idx),
                )
                item_nodes = compressed[len(current):]
                if _size(current + item_nodes) > budget:
                    logger.warning("单条内容超出 Telegraph 限制，已截断")
            current = current + item_nodes
        if len(current) > len(prefix) or not pages:
            pages.append(current)
        return pages

    async def _create_paged_telegraph(self, client, token: str, pages: list, page_title: str) -> str:
        """创建多页 Telegraph 页面并回填上一页/下一页链接"""
        created = []
        for idx, page_nodes in enumerate(pages):
            title = f"{page_title} ({idx+1}/{len(pages)})"
            resp = await client.post(
                "https://api.telegra.ph/createPage",
                json={
                    "access_token": token,
                    "title": title,
                    "author_name": "AI\u8ba2\u9605\u52a9\u624b",
                    "content": json.dumps(page_nodes, ensure_ascii=False),
                },
            )
            data = resp.json()
            if not data.get("ok"):
                logger.warning(f"Telegraph 创建失败(第{idx+1}页): {data}")
                break
            created.append((data["result"]["url"], data["result"]["path"]))
            await asyncio.sleep(0.5)

        if not created:
            return ""

        for idx, (url, path) in enumerate(created):
            nav = []
            if idx > 0:
                nav.append({"tag": "a", "attrs": {"href": created[idx-1][0]}, "children": ["\u2190 \u4e0a\u4e00\u9875"]})
            if idx < len(created) - 1:
                nav.append({"tag": "a", "attrs": {"href": created[idx+1][0]}, "children": ["\u4e0b\u4e00\u9875 \u2192"]})
            if not nav:
                continue
            page_nodes = pages[idx] + [{"tag": "hr"}, {"tag": "p", "children": nav}]
            await client.post(
                "https://api.telegra.ph/editPage",
                json={
                    "access_token": token,
                    "path": path,
                    "title": f"{page_title} ({idx+1}/{len(created)})",
                    "author_name": "AI\u8ba2\u9605\u52a9\u624b",
                    "content": json.dumps(page_nodes, ensure_ascii=False),
                },
            )
            await asyncio.sleep(0.5)
        return created[0][0]

    async def _create_telegraph_page(self, items: list, source: str, ai_summary: str = "", is_folo: bool = False, is_audio: bool = False, source_type: str = "") -> str:
        try:
            import httpx

            is_lingowhale_legacy = bool(items) and any(
                (it.get("theme_groups") or it.get("blocks") or it.get("daily_id"))
                for it in items
            )
            is_lingowhale = is_lingowhale_legacy or (source_type == "lingowhale_daily")

            async with httpx.AsyncClient(proxies=settings.PROXY_URL, timeout=15) as client:
                acct_resp = await client.post(
                    "https://api.telegra.ph/createAccount",
                    json={"short_name": "AI_SubAssistant", "author_name": "AI\u8ba2\u9605\u52a9\u624b"},
                )
                acct = acct_resp.json()
                if not acct.get("ok"):
                    logger.warning(f"\u521b\u5efaTelegraph\u8d26\u53f7\u5931\u8d25: {acct}")
                    return ""
                token = acct["result"]["access_token"]

                nodes = []
                pages = None
                if is_audio and items:
                    item = items[0]
                    item_title = item.get("title", "")
                    item_url = item.get("url", "")
                    audio_url = item.get("audio_url", "")
                    author = item.get("author", "") or item.get("feed_title", "")
                    published_at = item.get("published_at", "")
                    summary_text = ai_summary
                    vocab_text = ""
                    if ai_summary:
                        parts = ai_summary.split("\n\n", 1)
                        summary_text = parts[0].strip()
                        vocab_text = parts[1].strip() if len(parts) > 1 else ""
                    nodes.append({"tag": "h3", "children": ["\U0001f4cb \u4e2d\u6587\u6458\u8981"]})
                    nodes.append({"tag": "blockquote", "children": [summary_text or ai_summary]})
                    nodes.append({"tag": "hr"})
                    nodes.append({"tag": "h3", "children": ["\U0001f4dd \u91cd\u70b9\u8bcd\u6c47 / Key Vocabulary"]})
                    if vocab_text:
                        for line in vocab_text.splitlines():
                            line = line.strip()
                            if not line:
                                continue
                            if " — " in line or " - " in line:
                                sep = " — " if " — " in line else " - "
                                parts_v = line.split(sep, 1)
                                nodes.append({
                                    "tag": "p",
                                    "children": [
                                        {"tag": "b", "children": [parts_v[0].strip()]},
                                        f" — {parts_v[1].strip()}",
                                    ],
                                })
                            else:
                                nodes.append({"tag": "p", "children": [line]})
                    nodes.append({"tag": "hr"})
                    nodes.append({"tag": "h3", "children": ["\U0001f3a7 \u8282\u76ee\u4fe1\u606f"]})
                    if item_title:
                        nodes.append({"tag": "p", "children": [{"tag": "b", "children": ["\u6807\u9898: "]}, item_title]})
                    if author:
                        nodes.append({"tag": "p", "children": [{"tag": "b", "children": ["\u6765\u6e90: "]}, author]})
                    if published_at:
                        nodes.append({"tag": "p", "children": [{"tag": "b", "children": ["\u53d1\u5e03: "]}, str(published_at)[:10]]})
                    if item_url:
                        nodes.append({"tag": "p", "children": [{"tag": "a", "attrs": {"href": item_url}, "children": ["\u67e5\u770b\u539f\u6587"]}]})
                    if audio_url:
                        nodes.append({"tag": "p", "children": [{"tag": "a", "attrs": {"href": audio_url}, "children": ["\u6536\u542c\u97f3\u9891"]}]})
                    full_translation = item.get("full_translation", "")
                    transcription = item.get("transcription", "")
                    full_page_url = ""
                    if full_translation and transcription:
                        full_page_url = await self._create_audio_full_page(
                            client, token, item_title, source, transcription, full_translation,
                        )
                    if full_page_url:
                        nodes.append({"tag": "hr"})
                        nodes.append({"tag": "p", "children": [
                            {"tag": "a", "attrs": {"href": full_page_url}, "children": ["\U0001f4dd \u67e5\u770b\u5168\u6587\u8f6c\u5199\u4e0e\u7ffb\u8bd1"]}]})
                elif is_lingowhale:
                    merged_groups: list = []
                    seen: dict = {}
                    for entry in items:
                        for grp in entry.get("theme_groups") or []:
                            theme = grp.get("theme", "")
                            if not theme:
                                continue
                            if theme not in seen:
                                bucket = {"theme": theme, "entries": []}
                                seen[theme] = bucket
                                merged_groups.append(bucket)
                            seen[theme]["entries"].extend(grp.get("entries") or [])

                    if not merged_groups:
                        for entry in items:
                            daily_id = entry.get("daily_id", "")
                            for block in entry.get("blocks") or []:
                                theme = (block.get("theme") or "").strip()
                                if not theme:
                                    continue
                                if theme not in seen:
                                    bucket = {"theme": theme, "entries": []}
                                    seen[theme] = bucket
                                    merged_groups.append(bucket)
                                for content in block.get("contents") or []:
                                    for e in content.get("entry_list") or []:
                                        title = (e.get("bold_content") or "").strip()
                                        body = (e.get("content") or "").strip()
                                        source_name = (e.get("name") or "").strip()
                                        entry_id = (e.get("entry_id") or "").strip()
                                        image = ""
                                        surfaces = e.get("surface_url") or []
                                        if isinstance(surfaces, list) and surfaces:
                                            image = surfaces[0]
                                        elif isinstance(surfaces, str):
                                            image = surfaces
                                        if title and body and title.rstrip("。.").rstrip() == body.split("。")[0]:
                                            body = ""
                                        if not title and not body:
                                            continue
                                        entry_url = ""
                                        if daily_id and entry_id:
                                            entry_url = f"https://lingowhale.com/reader/web/{entry_id}?return=%2Fdaily-report%3Fdaily_id%3D{daily_id}"
                                        seen[theme]["entries"].append({
                                            "title": title, "source": source_name,
                                            "content": body, "image": image,
                                            "entry_id": entry_id,
                                            "url": entry_url,
                                        })

                    for entry in items:
                        rec = entry.get("rec_reason") or ""
                        if rec:
                            nodes.append({"tag": "blockquote", "children": [f"\u5bfc\u8bed\uff1a{rec}"]})

                    if merged_groups:
                        nodes.append({"tag": "h3", "children": ["\u4e3b\u9898\u5206\u5e03"]})
                        nodes.append({"tag": "hr"})
                        for grp in merged_groups:
                            nodes.append({"tag": "h3", "children": [f"\U0001f4ca {grp['theme']}"]})
                            for e in grp["entries"]:
                                title = e.get("title", "").strip()
                                body = e.get("content", "").strip()
                                src = e.get("source", "").strip()
                                img = e.get("image", "")
                                if title:
                                    nodes.append({
                                        "tag": "p",
                                        "children": [{"tag": "b", "children": [title.rstrip("\u3002.\uff0c\uff0c")]}, "\u3002"],
                                    })
                                if body:
                                    nodes.append({"tag": "p", "children": [body]})
                                entry_url = e.get("url", "")
                                if src:
                                    nodes.append({
                                        "tag": "p",
                                        "children": [{"tag": "i", "children": [f"\u2014 \u6e90\uff1a{src}"]}],
                                    })
                                if entry_url:
                                    nodes.append({
                                        "tag": "p",
                                        "children": [{"tag": "a", "attrs": {"href": entry_url}, "children": ["\u5728\u8bed\u9cb8\u4e2d\u67e5\u770b"]}],
                                    })
                                nodes.append({"tag": "hr"})

                else:
                    if ai_summary:
                        nodes.append({"tag": "blockquote", "children": [ai_summary]})
                        nodes.append({"tag": "hr"})

                    prefix = list(nodes)
                    pages = self._split_content_pages(items, is_folo, prefix)
                    nodes = pages[0] if pages else prefix

                if is_audio:
                    page_title = f"{source} - \u97f3\u9891\u6458\u8981"
                elif is_lingowhale:
                    page_title = source
                else:
                    page_title_suffix = "条内容" if is_folo else "条热门"
                    page_title = f"{source} - {len(items)}{page_title_suffix}"

                if pages and len(pages) > 1:
                    url = await self._create_paged_telegraph(client, token, pages, page_title)
                    if url:
                        logger.info(f"Telegraph 页面创建成功(共{len(pages)}页): {url}")
                    return url

                page_resp = await client.post(
                    "https://api.telegra.ph/createPage",
                    json={
                        "access_token": token,
                        "title": page_title,
                        "author_name": "AI\u8ba2\u9605\u52a9\u624b",
                        "content": json.dumps(nodes, ensure_ascii=False),
                    },
                )
                page = page_resp.json()
                if page.get("ok"):
                    page_url = page["result"]["url"]
                    logger.info(f"Telegraph\u9875\u9762\u521b\u5efa\u6210\u529f: {page_url}")
                    return page_url
                logger.warning(f"Telegraph\u521b\u5efa\u5931\u8d25: {page}")
                return ""
        except (Exception, asyncio.CancelledError) as e:
            logger.warning(f"Telegraph\u5f02\u5e38: {e}")
            return ""

    async def _create_audio_full_page(
        self, client, token: str, item_title: str, source: str,
        transcription: str, full_translation: str,
    ) -> str:
        try:
            nodes = []
            if item_title:
                nodes.append({"tag": "h3", "children": [item_title]})
                nodes.append({"tag": "hr"})
            nodes.append({"tag": "h3", "children": ["\U0001f399 \u82f1\u6587\u539f\u6587 (Full Transcription)"]})
            for para in transcription.split("\n"):
                para = para.strip()
                if para:
                    nodes.append({"tag": "p", "children": [para]})
            nodes.append({"tag": "hr"})
            nodes.append({"tag": "h3", "children": ["\U0001f4dd \u4e2d\u6587\u7ffb\u8bd1 (Chinese Translation)"]})
            for para in full_translation.split("\n"):
                para = para.strip()
                if para:
                    nodes.append({"tag": "p", "children": [para]})
            page_title = f"{source} - \u5168\u6587\u8f6c\u5199\u4e0e\u7ffb\u8bd1"
            page_resp = await client.post(
                "https://api.telegra.ph/createPage",
                json={
                    "access_token": token,
                    "title": page_title,
                    "author_name": "AI\u8ba2\u9605\u52a9\u624b",
                    "content": json.dumps(nodes, ensure_ascii=False),
                },
            )
            page = page_resp.json()
            if page.get("ok"):
                url = page["result"]["url"]
                logger.info(f"Telegraph \u5168\u6587\u9875\u9762\u521b\u5efa\u6210\u529f: {url}")
                return url
            logger.warning(f"Telegraph \u5168\u6587\u9875\u9762\u521b\u5efa\u5931\u8d25: {page}")
            return ""
        except Exception as e:
            logger.warning(f"Telegraph \u5168\u6587\u9875\u9762\u5f02\u5e38: {e}")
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

    async def send_token_expiration_warning(self, warning_message: str) -> Dict[str, Any]:
        """发送语鲸 token 过期警告到 Telegram"""
        bot_token = settings.TELEGRAM_BOT_TOKEN
        chat_id = settings.TELEGRAM_CHAT_ID
        if not bot_token or not chat_id:
            return {"success": False, "error": "Telegram未配置"}
        
        return await self._call_telegram_api(
            {"chat_id": chat_id, "text": warning_message, "parse_mode": "HTML"},
            bot_token,
        )
