import aiohttp
import asyncio
import html
import logging
import uuid
from typing import Dict, Any, Optional
from datetime import datetime
import json

from app.core.config import settings
from app.core.redis_client import redis_client, ttl_until_midnight
from app.core.url_security import (
    DEFAULT_MAX_REDIRECTS,
    UnsafeURLError,
    get_allowed_private_hosts,
    is_redirect_status,
    redact_url,
    resolve_redirect_url,
    validate_public_http_url,
)
from app.services.ai_service import _strip_markdown
from app.services.email_service import email_service
from app.services.rag_service import rag_service
from app.services.content_fetcher import is_tg_cdn_image_url, mark_folo_read, rewrite_tg_cdn_image_url
from app.services.telegraph_html import (
    collect_img_srcs,
    html_to_telegraph_nodes,
    nodes_have_img,
    rewrite_node_img_srcs,
)
from app.services.webhook_formatter import format_webhook_payload, inspect_webhook_response

logger = logging.getLogger(__name__)

TELEGRAPH_CONTENT_LIMIT = 60 * 1024
TELEGRAPH_NAV_RESERVE = 1024
TELEGRAPH_IMAGES_PER_ITEM = 12


def strip_content_html(items: list) -> list:
    out = []
    changed = False
    for it in items:
        if not isinstance(it, dict):
            out.append(it)
            continue
        item_copy = it
        if "content_html" in it:
            item_copy = {k: v for k, v in it.items() if k != "content_html"}
            changed = True
        tgroups = item_copy.get("theme_groups")
        if isinstance(tgroups, list) and any(
            isinstance(e, dict) and "content_html" in e
            for g in tgroups if isinstance(g, dict)
            for e in (g.get("entries") or [])
        ):
            if item_copy is it:
                item_copy = dict(it)
            new_groups = []
            for g in tgroups:
                if not isinstance(g, dict):
                    new_groups.append(g)
                    continue
                new_entries = [
                    {k: v for k, v in e.items() if k != "content_html"}
                    if isinstance(e, dict) and "content_html" in e
                    else e
                    for e in (g.get("entries") or [])
                ]
                new_groups.append({**g, "entries": new_entries})
            item_copy["theme_groups"] = new_groups
            changed = True
        out.append(item_copy)
    return out if changed else items


def _build_audio_message_text(source: str, ai_summary: str, telegraph_url: str) -> str:
    safe_source = html.escape(source or "", quote=False)
    safe_summary = html.escape(_strip_markdown(ai_summary or ""), quote=False)
    header = f"\U0001f3a7 <b>{safe_source}</b>"
    footer_lines = []
    if telegraph_url:
        safe_url = html.escape(telegraph_url, quote=True)
        footer_lines.append(f"\U0001f517 <a href=\"{safe_url}\">\u67e5\u770b\u7ffb\u8bd1\u8be6\u60c5</a>")
    footer = "\n".join(footer_lines)
    lines = [header]
    if safe_summary:
        lines.append(f"\n{safe_summary}")
    if footer:
        lines.append(f"\n{footer}")
    text = "\n".join(lines)
    if len(text) > 4096:
        overhead = len(header) + len(footer) + 2
        max_summary_len = 4096 - overhead - 10
        if max_summary_len > 50:
            safe_summary = safe_summary[:max_summary_len]
            lines = [header, f"\n{safe_summary}"]
            if footer:
                lines.append(f"\n{footer}")
            text = "\n".join(lines)
        else:
            text = text[:4096]
    return text


def _build_folo_message_text(
    source: str,
    total: int,
    ai_summary: str,
    telegraph_url: str,
    raw_total: Optional[int] = None,
    passed_count: int = 0,
) -> str:
    safe_source = html.escape(source or "", quote=False)
    safe_summary = html.escape(_strip_markdown(ai_summary or ""), quote=False)
    header = f"\U0001f4ec <b>{safe_source}</b>"
    if total > 0:
        if raw_total and raw_total > total:
            suffix = f"（其余 {passed_count} 条附于全文页末）" if passed_count > 0 else ""
            footer_lines = [f"\U0001f4e8 从 <b>{raw_total}</b> 条中精选 <b>{total}</b> 条内容{suffix}"]
        else:
            footer_lines = [f"\U0001f4e8 <b>{total}</b> \u6761\u5185\u5bb9"]
    else:
        footer_lines = ["\U0001f4ed \u6682\u65e0\u66f4\u65b0"]
    if telegraph_url:
        safe_url = html.escape(telegraph_url, quote=True)
        footer_lines.append(f"\U0001f517 <a href=\"{safe_url}\">\u67e5\u770b\u5168\u6587\u8be6\u60c5</a>")
    footer = "\n".join(footer_lines)
    lines = [header]
    if safe_summary:
        lines.append(f"\n{safe_summary}")
    lines.append(f"\n{footer}")
    text = "\n".join(lines)
    if len(text) > 4096:
        overhead = len(header) + len(footer) + 2
        max_summary_len = 4096 - overhead - 10
        if max_summary_len > 50:
            safe_summary = safe_summary[:max_summary_len]
            lines = [header, f"\n{safe_summary}", f"\n{footer}"]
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
    if timestamp is None:
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    reason_map = {
        "max_retries_exceeded": "达到最大重试次数",
        "exception": "处理异常",
        "cancelled": "处理被取消",
        "stale_processing": "处理超时(卡住恢复)",
    }
    reason_text = html.escape(reason_map.get(failure_reason, str(failure_reason)), quote=False)
    safe_source = html.escape(str(source or ""), quote=False)
    safe_sub_type = html.escape(str(sub_type or ""), quote=False)
    safe_timestamp = html.escape(str(timestamp), quote=False)

    header = "🔴 <b>订阅处理失败</b>"
    lines = [
        header,
        f"\n📌 <b>订阅</b>: {safe_source}",
        f"\n📂 <b>类型</b>: {safe_sub_type}",
        f"\n❌ <b>失败原因</b>: {reason_text}",
        f"\n🔢 <b>重试次数</b>: {retry_count}",
        f"\n🕐 <b>时间</b>: {safe_timestamp}",
    ]

    if error_detail:
        error_short = error_detail[:200] + ("..." if len(error_detail) > 200 else "")
        safe_error = html.escape(error_short, quote=False)
        lines.append(f"\n📝 <b>错误详情</b>: <code>{safe_error}</code>")

    lines.append("\n⚠️ 请检查订阅配置或稍后重试")

    text = "\n".join(lines)
    if len(text) > 4096:
        text = text[:4093] + "..."
    return text


class NotificationService:
    TELEGRAPH_TOKEN_CACHE_KEY = "telegraph:access_token"
    TELEGRAPH_TOKEN_TTL = 30 * 86400

    def __init__(self):
        self._telegraph_token: Optional[str] = None

    async def send_notification(self, notification_data: Dict[str, Any]) -> Dict[str, Any]:
        try:
            notification_type = notification_data.get("type", "webhook")
            if notification_type == "telegram":
                result = await self._send_telegram_notification(notification_data)
                is_failure = bool(notification_data.get("data", {}).get("is_failure_notification"))
                if result.get("success") and not is_failure:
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
            items = strip_content_html(sub_data.get("items", []))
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
                if sub_data.get("skip_ai") and ai_summary:
                    text = ai_summary[:4096]
                else:
                    text = "\u6682\u65e0\u6570\u636e"
                tg_payload: Dict[str, Any] = {
                    "chat_id": chat_id,
                    "text": text,
                    "parse_mode": "HTML",
                }
                if sub_data.get("is_failure_notification") and sub_id:
                    tg_payload["reply_markup"] = {
                        "inline_keyboard": [[
                            {"text": "\U0001f504 \u7acb\u5373\u91cd\u8bd5", "callback_data": f"act:rt:{sub_id}"},
                            {"text": "\u2699\ufe0f \u4fee\u6539\u914d\u7f6e", "callback_data": f"cfgs:{sub_id}"},
                            {"text": "\U0001f4cb \u67e5\u770b\u8be6\u60c5", "callback_data": f"act:st:{sub_id}"},
                        ]]
                    }
                result = await self._call_telegram_api(
                    tg_payload,
                    bot_token, sub_id,
                )
                return {**result, "message_ids": [result.get("message_id")] if result.get("success") else [], "telegraph_url": None}

            telegram_style = data.get("ai_style", "normal")
            source_type = sub_data.get("source_type", "")
            raw_total = sub_data.get("raw_total")
            passed_items = sub_data.get("passed_items") or []
            sub_config = data.get("config") or {}
            has_folo_entries = is_folo or bool(sub_data.get("all_folo_entries")) or any(
                it.get("origin_source_type") == "folo" and it.get("entry_id")
                for it in items
            )
            telegraph_url = await self._create_telegraph_page(
                items,
                source,
                ai_summary,
                is_folo=is_folo,
                is_audio=is_audio,
                source_type=source_type,
                passed_items=passed_items,
            )

            result1 = await self._send_summary_text(
                chat_id, bot_token, sub_id, source, total, ai_summary, telegraph_url,
                telegram_style, is_folo=has_folo_entries and not is_audio, is_audio=is_audio,
                raw_total=raw_total, passed_count=len(passed_items),
            )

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

            # Folo / 综合资讯池内含 Folo 条目: 存储条目ID用于撤销已读 + 自动标记为已读（含被 Pass 的低分条目）
            if ok and has_folo_entries and not is_audio and sub_id and msg_ids:
                entry_ids = []
                titles = []
                seen_eids = set()
                tok_map: Dict[str, list] = {}
                for item in items:
                    if not is_folo and item.get("origin_source_type") != "folo":
                        continue
                    eid = item.get("entry_id")
                    if eid and eid not in seen_eids:
                        seen_eids.add(eid)
                        entry_ids.append(eid)
                        titles.append(item.get("title", ""))
                        tok = item.get("folo_token") or sub_config.get("folo_token") or ""
                        tok_map.setdefault(tok, []).append(eid)

                mark_passed = bool(sub_config.get("folo_mark_passed_read", True))
                if mark_passed:
                    extra_pool = sub_data.get("all_folo_entries") or passed_items or []
                    for pe in extra_pool:
                        eid = pe.get("entry_id")
                        if eid and eid not in seen_eids:
                            seen_eids.add(eid)
                            entry_ids.append(eid)
                            t = pe.get("title", "")
                            titles.append(f"[未入选] {t}" if t else "[未入选]")
                            tok = pe.get("folo_token") or sub_config.get("folo_token") or ""
                            tok_map.setdefault(tok, []).append(eid)

                if entry_ids:
                    push_key = f"folo:push:{sub_id}:{msg_ids[0]}"
                    await redis_client.set_cache(push_key, {
                        "entry_ids": entry_ids,
                        "titles": titles,
                        "view_category": sub_data.get("folo_view_category"),
                    }, ttl_until_midnight())
                    for tok, eids in tok_map.items():
                        asyncio.ensure_future(mark_folo_read(eids, token=tok or None))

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

    async def _send_summary_text(
        self,
        chat_id: str,
        bot_token: str,
        sub_id: str,
        source: str,
        total: int,
        ai_summary: str,
        telegraph_url: str,
        style: str = "normal",
        is_folo: bool = False,
        is_audio: bool = False,
        raw_total: Optional[int] = None,
        passed_count: int = 0,
    ) -> dict:
        is_reminder = False
        if is_audio:
            text = _build_audio_message_text(source, ai_summary, telegraph_url)
        elif is_folo:
            text = _build_folo_message_text(
                source, total, ai_summary, telegraph_url,
                raw_total=raw_total, passed_count=passed_count,
            )
        else:
            safe_source = html.escape(source or "", quote=False)
            safe_summary = html.escape(_strip_markdown(ai_summary or ""), quote=False)
            header = f"\U0001f4ec <b>{safe_source}</b>"
            is_reminder = "\u63d0\u9192" in (source or "")
            if is_reminder:
                footer_lines = [f"\U0001f514 <b>{total}</b> \u6761\u63d0\u9192"]
            elif raw_total and raw_total > total:
                suffix = f"（其余 {passed_count} 条附于全文页末）" if passed_count > 0 else ""
                footer_lines = [f"\U0001f4ca 从 <b>{raw_total}</b> 条中精选 <b>{total}</b> 条高分内容{suffix}"]
            else:
                footer_lines = [f"\U0001f4ca <b>{total}</b> \u6761\u70ed\u95e8\u8bdd\u9898"]
            if telegraph_url:
                safe_url = html.escape(telegraph_url, quote=True)
                footer_lines.append(f"\U0001f517 <a href=\"{safe_url}\">\u67e5\u770b\u5168\u6587\u8be6\u60c5</a>")
            footer = "\n".join(footer_lines)
            lines = [header]
            if safe_summary:
                lines.append(f"\n{safe_summary}")
            lines.append(f"\n{footer}")
            text = "\n".join(lines)
            if len(text) > 4096:
                overhead = len(header) + len(footer) + 2
                max_summary_len = 4096 - overhead - 10
                if max_summary_len > 50:
                    safe_summary = safe_summary[:max_summary_len]
                    lines = [header, f"\n{safe_summary}", f"\n{footer}"]
                    text = "\n".join(lines)
                else:
                    text = text[:4096]

        markup = self._build_inline_keyboard(sub_id, style, is_folo=is_folo)
        if is_reminder:
            markup = (
                {"inline_keyboard": [[{"text": "⚙️ 配置", "callback_data": f"cfgp:{sub_id}"}]]}
                if sub_id
                else {"inline_keyboard": []}
            )
        return await self._call_telegram_api(
            {"chat_id": chat_id, "text": text[:4096], "parse_mode": "HTML", "disable_web_page_preview": True, "reply_markup": markup},
            bot_token, sub_id,
        )

    def _build_inline_keyboard(self, sub_id: str, style: str = "normal", is_folo: bool = False, page_identifier: str = "") -> dict:
        buttons = []
        if sub_id:
            buttons.append([
                {"text": "\U0001f504 \u6362\u98ce\u683c", "callback_data": f"change_style:{sub_id}:{style}"},
                {"text": "⚙️ 配置", "callback_data": f"cfgp:{sub_id}"},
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
            url = item.get("url") or item.get("link", "")
            fallback_url = item.get("fallback_url", "")
            summary = item.get("summary", "")
            image = item.get("image", "")
            author = item.get("author", "")
            feed_title = item.get("feed_title", "")
            origin_sub_name = item.get("origin_sub_name", "")
            merged_sources = item.get("merged_sources") or []
            nodes.append({
                "tag": "h3",
                "children": [f"{start_index + i + 1}. {title}"],
            })
            if merged_sources:
                src_text = "、".join(str(s) for s in merged_sources[:5]) + "（已跨源去重合并）"
                nodes.append({
                    "tag": "p",
                    "children": [{"tag": "b", "children": ["来源: "]}, src_text],
                })
            elif is_folo or origin_sub_name:
                source_parts = [p for p in (origin_sub_name, author, feed_title if feed_title != origin_sub_name else "") if p]
                if source_parts:
                    nodes.append({
                        "tag": "p",
                        "children": [{"tag": "b", "children": ["来源: "]}, " — ".join(source_parts)],
                    })
            elif hot:
                nodes.append({
                    "tag": "p",
                    "children": [{"tag": "b", "children": ["\u70ed\u5ea6: "]}, hot],
                })

            # AI 评分、富化摘要（快讯要点/前情提要/影响解读）置于图片与正文之前，先看摘要再决定是否精读
            ai_score = item.get("ai_score")
            ai_reason = item.get("ai_reason")
            if ai_score is not None:
                score_line = f"⭐ 评分: {ai_score}/10"
                if ai_reason and ai_reason != "Analysis failed":
                    score_line += f" — {ai_reason}"
                nodes.append({
                    "tag": "p",
                    "children": [{"tag": "i", "children": [score_line]}],
                })

            enriched_blocks = item.get("enriched_blocks") or []
            if enriched_blocks:
                for blk in enriched_blocks:
                    blk_title = str(blk.get("title") or blk.get("id") or "").strip()
                    blk_content = str(blk.get("content") or "").strip()
                    if not blk_content:
                        continue
                    nodes.append({
                        "tag": "blockquote",
                        "children": [{"tag": "b", "children": [f"{blk_title}："]}, blk_content],
                    })
                    refs = blk.get("refs") or []
                    if refs:
                        ref_labels = ", ".join(
                            f"{r.get('date', '')} {r.get('source', '')}".strip()
                            for r in refs
                            if isinstance(r, dict)
                        )
                        if ref_labels:
                            nodes.append({
                                "tag": "p",
                                "children": [{"tag": "i", "children": [f"↳ 历史参考：{ref_labels}"]}],
                            })
            else:
                viewpoints = item.get("viewpoints") or []
                ai_item_summary = str(item.get("ai_item_summary") or "").strip()
                if viewpoints:
                    vp_text = "；".join(str(v) for v in viewpoints[:4])
                    nodes.append({
                        "tag": "blockquote",
                        "children": [{"tag": "b", "children": ["核心要点："]}, vp_text],
                    })
                elif ai_item_summary and ai_item_summary != str(summary or "").strip():
                    nodes.append({
                        "tag": "blockquote",
                        "children": [{"tag": "b", "children": ["要点："]}, ai_item_summary],
                    })

            item_images = item.get("images")
            if item_images is None:
                item_images = [image] if image else []
            content_html = item.get("content_html") or ""
            article_nodes = []
            if content_html:
                article_nodes = html_to_telegraph_nodes(content_html, text_limit=summary_cap)
            if article_nodes:
                if not nodes_have_img(article_nodes):
                    nodes.extend(self._image_nodes(item_images))
                nodes.extend(article_nodes)
            else:
                nodes.extend(self._image_nodes(item_images))
                body_text = item.get("content") or summary
                if body_text:
                    text = body_text if summary_cap is None else body_text[:summary_cap]
                    nodes.append({"tag": "p", "children": [text]})
            if url or fallback_url:
                links: list = []
                if url:
                    links.append({"tag": "a", "attrs": {"href": url}, "children": ["查看详情"]})
                if fallback_url:
                    if links:
                        links.append(" ｜ ")
                    links.append({"tag": "a", "attrs": {"href": fallback_url}, "children": ["语鲸原页"]})
                nodes.append({"tag": "p", "children": links})
            nodes.append({"tag": "hr"})
        return nodes

    def _image_nodes(self, item_images: list) -> list:
        nodes = []
        rendered = []
        for src in item_images:
            if not src or src in rendered:
                continue
            rendered.append(src)
            nodes.append({"tag": "img", "attrs": {"src": src}})
            if len(rendered) >= TELEGRAPH_IMAGES_PER_ITEM:
                break
        return nodes

    def _build_passed_items_nodes(self, passed_items: list) -> list:
        """构建被 Pass（低分/超额未入选）条目的合并速览与原文链接区，附加在 Telegraph 页末。"""
        if not passed_items:
            return []
        nodes: list = [
            {"tag": "h3", "children": [f"📎 其他未入选内容速览（共 {len(passed_items)} 条）"]},
        ]

        # 主题/来源分布小结，便于快速扫视全局
        source_counts: Dict[str, int] = {}
        tag_counts: Dict[str, int] = {}
        for it in passed_items:
            src_label = (it.get("feed_title") or it.get("author") or "").strip()
            if src_label:
                source_counts[src_label] = source_counts.get(src_label, 0) + 1
            for tg in (it.get("ai_tags") or [])[:2]:
                ts = str(tg).strip()
                if ts:
                    tag_counts[ts] = tag_counts.get(ts, 0) + 1

        summary_bits = []
        if tag_counts:
            top_tags = sorted(tag_counts.items(), key=lambda kv: -kv[1])[:6]
            summary_bits.append("涉及主题：" + "、".join(f"{k}({v})" for k, v in top_tags))
        if source_counts:
            top_srcs = sorted(source_counts.items(), key=lambda kv: -kv[1])[:5]
            summary_bits.append("主要来源：" + "、".join(f"{k}({v})" for k, v in top_srcs))
        if summary_bits:
            nodes.append({
                "tag": "blockquote",
                "children": ["以下条目未达到当前评分阈值或条数上限，按评分由高到低保留速览与原文链接。\n" + " ｜ ".join(summary_bits)],
            })

        li_nodes = []
        for it in passed_items[:80]:
            title = (it.get("title") or "(无标题)").strip()
            url = (it.get("url") or it.get("link") or "").strip()
            score = it.get("ai_score")
            reason = (it.get("ai_item_summary") or it.get("ai_reason") or "").strip()
            if reason == "Analysis failed":
                reason = ""
            src_label = (it.get("feed_title") or it.get("author") or "").strip()

            children: list = []
            if score is not None:
                children.append({"tag": "b", "children": [f"[{score}分] "]})
            if url:
                children.append({"tag": "a", "attrs": {"href": url}, "children": [title]})
            else:
                children.append(title)
            if src_label:
                children.append(f" ({src_label})")
            if reason:
                children.append(f" — {reason[:120]}")
            li_nodes.append({"tag": "li", "children": children})

        if li_nodes:
            nodes.append({"tag": "ul", "children": li_nodes})
        return nodes

    def _split_nodes_into_pages(self, node_blocks: list, prefix: Optional[list] = None) -> list:
        """将任意 Telegraph 节点块列表按 60KB 上限切分为多页（适用于语鲸全文页及附带未入选区）。"""
        budget = TELEGRAPH_CONTENT_LIMIT - TELEGRAPH_NAV_RESERVE
        base_prefix = list(prefix or [])
        pages: list = []
        current: list = list(base_prefix)

        def _size(ns: list) -> int:
            return len(json.dumps(ns, ensure_ascii=False).encode("utf-8"))

        for block in node_blocks:
            block_nodes = block if isinstance(block, list) else [block]
            if not block_nodes:
                continue
            if _size(current + block_nodes) > budget and len(current) > len(base_prefix):
                pages.append(current)
                current = []
            if _size(current + block_nodes) > budget:
                # 单块过大时逐节点切分
                for n in block_nodes:
                    if _size(current + [n]) > budget and current:
                        pages.append(current)
                        current = []
                    current.append(n)
            else:
                current.extend(block_nodes)
        if current or not pages:
            pages.append(current)
        return pages

    async def _prepare_telegraph_images(self, client, pages: list) -> list:
        """将 Telegraph 页面内的 cdn*.telesco.pe 图片改写为持久化缓存代理地址并提前预热缓存。"""
        proxied_to_warm: list = []

        def _rewriter(src: str) -> Optional[str]:
            if not src:
                return None
            if is_tg_cdn_image_url(src):
                new_src = rewrite_tg_cdn_image_url(src)
                if new_src != src and new_src not in proxied_to_warm:
                    proxied_to_warm.append(new_src)
                return new_src
            return src

        rewritten_pages = [rewrite_node_img_srcs(p, _rewriter) for p in pages]
        if proxied_to_warm:
            sem = asyncio.Semaphore(6)

            async def _warm(u: str) -> None:
                async with sem:
                    try:
                        await client.head(u, timeout=6.0)
                    except Exception:
                        pass

            await asyncio.gather(*[_warm(u) for u in proxied_to_warm[:30]], return_exceptions=True)
            logger.info(f"Telegraph TG CDN 图片代理改写并预热完成: {len(proxied_to_warm)} 张")
        return rewritten_pages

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

    async def _get_telegraph_token(self, client, *, force_refresh: bool = False) -> str:
        if not force_refresh:
            if settings.TELEGRAPH_ACCESS_TOKEN:
                return settings.TELEGRAPH_ACCESS_TOKEN
            if self._telegraph_token:
                return self._telegraph_token
            if redis_client.redis:
                try:
                    cached = await redis_client.get_cache(self.TELEGRAPH_TOKEN_CACHE_KEY)
                    if isinstance(cached, dict) and cached.get("access_token"):
                        self._telegraph_token = cached["access_token"]
                        return self._telegraph_token
                except Exception as e:
                    logger.debug(f"读取Telegraph缓存token失败: {e}")

        acct_resp = await client.post(
            "https://api.telegra.ph/createAccount",
            json={"short_name": "AI_SubAssistant", "author_name": "AI\u8ba2\u9605\u52a9\u624b"},
        )
        acct = acct_resp.json()
        if not acct.get("ok"):
            logger.warning(f"\u521b\u5efaTelegraph\u8d26\u53f7\u5931\u8d25: {acct}")
            return ""
        token = acct["result"]["access_token"]
        self._telegraph_token = token
        if redis_client.redis:
            try:
                await redis_client.set_cache(
                    self.TELEGRAPH_TOKEN_CACHE_KEY,
                    {"access_token": token},
                    self.TELEGRAPH_TOKEN_TTL,
                )
            except Exception as e:
                logger.debug(f"缓存Telegraph token失败: {e}")
        return token

    async def _create_telegraph_page(
        self,
        items: list,
        source: str,
        ai_summary: str = "",
        is_folo: bool = False,
        is_audio: bool = False,
        source_type: str = "",
        passed_items: Optional[list] = None,
    ) -> str:
        try:
            import httpx

            is_lingowhale_legacy = bool(items) and any(
                (it.get("theme_groups") or it.get("blocks") or it.get("daily_id"))
                for it in items
            )
            is_lingowhale = is_lingowhale_legacy or (source_type == "lingowhale_daily")

            async with httpx.AsyncClient(proxies=settings.PROXY_URL, timeout=15) as client:
                token = await self._get_telegraph_token(client)
                if not token:
                    return ""

                nodes = []
                pages = None
                if is_audio and items:
                    item = items[0]
                    item_title = item.get("title", "")
                    item_url = item.get("url") or item.get("link", "")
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
                        entry_blocks: list = []
                        for grp in merged_groups:
                            entry_blocks.append([{"tag": "h3", "children": [f"\U0001f4ca {grp['theme']}"]}])
                            for e in grp["entries"]:
                                blk_nodes: list = []
                                full_title = (e.get("full_title") or "").strip()
                                title = (e.get("title") or "").strip()
                                heading = full_title or title
                                body = (e.get("content") or "").strip()
                                full_content = (e.get("full_content") or "").strip()
                                content_html = (e.get("content_html") or "").strip()
                                viewpoints = e.get("viewpoints") or []
                                src = (e.get("author") or e.get("source") or "").strip()
                                img = (e.get("image") or "").strip()
                                orig_url = (e.get("orig_url") or "").strip()
                                entry_url = (e.get("url") or "").strip()

                                if heading:
                                    blk_nodes.append({
                                        "tag": "h4",
                                        "children": [heading.rstrip("\u3002.\uff0c")],
                                    })
                                if src:
                                    blk_nodes.append({
                                        "tag": "p",
                                        "children": [{"tag": "i", "children": [f"\u2014 \u6e90\uff1a{src}"]}],
                                    })
                                # 摘要与观点放在正文与图片之前
                                if viewpoints:
                                    vp_text = "；".join(str(v) for v in viewpoints[:4])
                                    blk_nodes.append({
                                        "tag": "blockquote",
                                        "children": [{"tag": "b", "children": ["核心要点："]}, vp_text],
                                    })
                                elif body and (full_content or content_html):
                                    blk_nodes.append({
                                        "tag": "blockquote",
                                        "children": [{"tag": "b", "children": ["日报速览："]}, body],
                                    })

                                # 全文渲染（优先富文本 HTML，其次纯文本段落，最后回退短摘要）
                                article_nodes = []
                                if content_html:
                                    article_nodes = html_to_telegraph_nodes(content_html, text_limit=12000)
                                if article_nodes:
                                    if img and not nodes_have_img(article_nodes):
                                        blk_nodes.extend(self._image_nodes([img]))
                                    blk_nodes.extend(article_nodes)
                                elif full_content:
                                    if img:
                                        blk_nodes.extend(self._image_nodes([img]))
                                    for para in full_content[:12000].split("\n"):
                                        para = para.strip()
                                        if para:
                                            blk_nodes.append({"tag": "p", "children": [para]})
                                else:
                                    if img:
                                        blk_nodes.extend(self._image_nodes([img]))
                                    if body:
                                        blk_nodes.append({"tag": "p", "children": [body]})

                                link_children: list = []
                                if orig_url:
                                    link_children.append({"tag": "a", "attrs": {"href": orig_url}, "children": ["查看原文"]})
                                if entry_url:
                                    if link_children:
                                        link_children.append(" ｜ ")
                                    link_children.append({"tag": "a", "attrs": {"href": entry_url}, "children": ["语鲸原页"]})
                                if link_children:
                                    blk_nodes.append({"tag": "p", "children": link_children})
                                blk_nodes.append({"tag": "hr"})
                                entry_blocks.append(blk_nodes)

                        pages = self._split_nodes_into_pages(entry_blocks, prefix=nodes)
                        nodes = pages[0] if pages else nodes

                else:
                    if ai_summary:
                        nodes.append({"tag": "blockquote", "children": [ai_summary]})
                        nodes.append({"tag": "hr"})

                    prefix = list(nodes)
                    pages = self._split_content_pages(items, is_folo, prefix)
                    if passed_items:
                        passed_nodes = self._build_passed_items_nodes(passed_items)
                        if passed_nodes:
                            budget = TELEGRAPH_CONTENT_LIMIT - TELEGRAPH_NAV_RESERVE
                            last_page = pages[-1]
                            combined = last_page + passed_nodes
                            if len(json.dumps(combined, ensure_ascii=False).encode("utf-8")) <= budget:
                                pages[-1] = combined
                            else:
                                extra_pages = self._split_nodes_into_pages([passed_nodes])
                                pages.extend(extra_pages)
                    nodes = pages[0] if pages else prefix

                # 对所有页面中的 cdn*.telesco.pe 图片执行代理改写与预热
                if pages and len(pages) > 1:
                    pages = await self._prepare_telegraph_images(client, pages)
                    nodes = pages[0]
                else:
                    prepared = await self._prepare_telegraph_images(client, [nodes])
                    nodes = prepared[0]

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
                if not page.get("ok") and page.get("error") == "ACCESS_TOKEN_INVALID" and not settings.TELEGRAPH_ACCESS_TOKEN:
                    token = await self._get_telegraph_token(client, force_refresh=True)
                    if token:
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

    @staticmethod
    def _chunk_text_to_paragraphs(text: str, max_chars: int = 1200) -> list:
        """将超长单行文本（如 Whisper 无换行转录）按句末标点切分为易读段落，避免单节点超 Telegraph 64KB 限制。"""
        paragraphs: list = []
        for raw_line in (text or "").split("\n"):
            para = raw_line.strip()
            if not para:
                continue
            while len(para) > max_chars:
                # 优先在句末标点处断段
                cut = -1
                for sep in ("。", "！", "？", ". ", "! ", "? ", "；", "; "):
                    pos = para.rfind(sep, max_chars // 2, max_chars)
                    if pos > cut:
                        cut = pos + len(sep)
                if cut <= 0:
                    cut = para.rfind(" ", max_chars // 2, max_chars)
                if cut <= 0:
                    cut = max_chars
                chunk = para[:cut].strip()
                if chunk:
                    paragraphs.append(chunk)
                para = para[cut:].strip()
            if para:
                paragraphs.append(para)
        return paragraphs

    async def _create_audio_full_page(
        self, client, token: str, item_title: str, source: str,
        transcription: str, full_translation: str,
    ) -> str:
        try:
            prefix: list = []
            if item_title:
                prefix.append({"tag": "h3", "children": [item_title]})
                prefix.append({"tag": "hr"})

            blocks: list = [
                [{"tag": "h3", "children": ["\U0001f4dd \u4e2d\u6587\u7ffb\u8bd1 (Chinese Translation)"]}],
            ]
            for para in self._chunk_text_to_paragraphs(full_translation):
                blocks.append([{"tag": "p", "children": [para]}])
            blocks.append([{"tag": "hr"}])
            blocks.append([{"tag": "h3", "children": ["\U0001f399 \u82f1\u6587\u539f\u6587 (Full Transcription)"]}])
            for para in self._chunk_text_to_paragraphs(transcription):
                blocks.append([{"tag": "p", "children": [para]}])

            pages = self._split_nodes_into_pages(blocks, prefix=prefix)
            page_title = f"{source} - \u5168\u6587\u8f6c\u5199\u4e0e\u7ffb\u8bd1"
            if len(pages) > 1:
                url = await self._create_paged_telegraph(client, token, pages, page_title)
                if url:
                    logger.info(f"Telegraph \u5168\u6587\u9875\u9762\u521b\u5efa\u6210\u529f(\u5171{len(pages)}\u9875): {url}")
                return url

            page_resp = await client.post(
                "https://api.telegra.ph/createPage",
                json={
                    "access_token": token,
                    "title": page_title,
                    "author_name": "AI\u8ba2\u9605\u52a9\u624b",
                    "content": json.dumps(pages[0], ensure_ascii=False),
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
        allowed_hosts = get_allowed_private_hosts(settings)
        try:
            current_url = await validate_public_http_url(
                webhook_url, allow_private_hosts=allowed_hosts
            )
        except UnsafeURLError as e:
            logger.warning(f"Webhook URL 被安全策略拦截 ({redact_url(webhook_url)}): {e}")
            return {"success": False, "error": f"不安全的Webhook URL: {e}"}

        try:
            sub_config = data.get("config") or {}
            platform = (
                data.get("webhook_platform")
                or sub_config.get("webhook_platform")
                or settings.WEBHOOK_PLATFORM
                or "generic"
            )
            custom_template = sub_config.get("webhook_template")
            payload = format_webhook_payload(
                platform, data, custom_template=custom_template
            )
            conn = aiohttp.TCPConnector(force_close=True)
            async with aiohttp.ClientSession(connector=conn) as session:
                method = "POST"
                req_kwargs: Dict[str, Any] = {
                    "json": payload,
                    "timeout": aiohttp.ClientTimeout(total=settings.WEBHOOK_TIMEOUT),
                    "allow_redirects": False,
                }
                for hop in range(DEFAULT_MAX_REDIRECTS + 1):
                    await validate_public_http_url(current_url, allow_private_hosts=allowed_hosts)
                    async with session.request(method, current_url, **req_kwargs) as response:
                        if is_redirect_status(response.status) and response.headers.get("Location"):
                            if hop == DEFAULT_MAX_REDIRECTS:
                                return {"success": False, "error": "Webhook重定向次数过多"}
                            current_url = resolve_redirect_url(
                                current_url, response.headers["Location"]
                            )
                            if response.status == 303 or (
                                response.status in (301, 302) and method == "POST"
                            ):
                                method = "GET"
                                req_kwargs.pop("json", None)
                            continue
                        resp_text = await response.text()
                        ok, err_detail = inspect_webhook_response(
                            platform, response.status, resp_text
                        )
                        if ok:
                            logger.info(
                                f"Webhook通知发送成功({platform}): {data.get('subscription_id')} -> {redact_url(current_url)}"
                            )
                            return {
                                "success": True,
                                "message": "Webhook通知发送成功",
                                "status_code": response.status,
                                "platform": platform,
                            }
                        logger.error(
                            f"Webhook通知发送失败 ({platform}, {redact_url(current_url)}): {err_detail}"
                        )
                        return {
                            "success": False,
                            "error": f"Webhook通知发送失败: {err_detail}",
                            "status_code": response.status,
                        }
                return {"success": False, "error": "Webhook重定向次数过多"}
        except UnsafeURLError as e:
            logger.warning(f"Webhook重定向目标被拦截: {e}")
            return {"success": False, "error": f"不安全的Webhook重定向目标: {e}"}
        except aiohttp.ClientError as e:
            logger.error(f"Webhook请求失败: {e}")
            return {"success": False, "error": f"Webhook请求失败: {str(e)}"}
        except asyncio.TimeoutError:
            logger.error(f"Webhook请求超时: {settings.WEBHOOK_TIMEOUT}秒")
            return {"success": False, "error": "Webhook请求超时"}

    async def _send_email_notification(self, data: Dict[str, Any]) -> Dict[str, Any]:
        sub_data = data.get("data") or {}
        sub_config = data.get("config") or {}
        source = str(sub_data.get("source") or "AI订阅助手")
        ai_summary = str(sub_data.get("ai_summary") or sub_data.get("summary") or "")
        items = sub_data.get("items") or []
        telegraph_url = str(sub_data.get("telegraph_url") or "")
        explicit_to = sub_config.get("email_to")
        if isinstance(explicit_to, str):
            explicit_to = [a.strip() for a in explicit_to.split(",") if a.strip()]
        result = await email_service.send_digest(
            source,
            ai_summary,
            items,
            telegraph_url=telegraph_url,
            recipients=explicit_to if isinstance(explicit_to, list) else None,
        )
        if result.get("success") and not sub_data.get("is_failure_notification"):
            await self._save_history(data, {"message_ids": [], "telegraph_url": telegraph_url or None})
        return result

    async def _send_sms_notification(self, data: Dict[str, Any]) -> Dict[str, Any]:
        logger.warning(f"短信通知未实现: {data.get('subscription_id')}")
        return {"success": False, "error": "短信通知尚未实现，请使用telegram或webhook方式"}

    async def send_token_expiration_warning(self, warning_message: str) -> Dict[str, Any]:
        """发送语鲸 token 过期警告到 Telegram"""
        bot_token = settings.TELEGRAM_BOT_TOKEN
        chat_id = settings.TELEGRAM_CHAT_ID
        if not bot_token or not chat_id:
            return {"success": False, "error": "Telegram未配置"}

        safe_text = html.escape(warning_message or "", quote=False)
        return await self._call_telegram_api(
            {"chat_id": chat_id, "text": safe_text, "parse_mode": "HTML"},
            bot_token,
        )
