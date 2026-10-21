import asyncio
import html
import json
import logging
from typing import Any, Dict, List, Optional

import aiohttp

from app.core.config import settings
from app.core.redis_client import redis_client, ttl_until_midnight
from app.services.ai_service import AIService
from app.services.notification_service import NotificationService
from app.services.rag_service import rag_service
from app.services.content_fetcher import ContentFetcher, mark_folo_unread, fetch_rss_feed, resolve_rss_feed_url
from app.services.notification_service import _build_folo_message_text
from app.services.subscription_service import SubscriptionService

logger = logging.getLogger(__name__)

STYLE_CYCLE = ["normal", "humorous", "detailed", "concise"]


class TelegramPolling:
    """Telegram Bot 轮询服务——处理Inline按钮回调"""

    def __init__(self):
        self.bot_token = settings.TELEGRAM_BOT_TOKEN
        self.chat_id = settings.TELEGRAM_CHAT_ID
        self.ai_service = AIService()
        self.notification_service = NotificationService()
        self.content_fetcher = ContentFetcher()
        self._running = False
        self._offset = 0
        self._session: Optional[aiohttp.ClientSession] = None
        # {chat_id: {"step": str, "data": dict}} — 交互式创建订阅的会话状态
        self._subscribe_sessions: Dict[int, Dict] = {}

    def _create_session(self) -> aiohttp.ClientSession:
        """创建带 force_close 的 session，避免代理连接池返回过期连接"""
        conn = aiohttp.TCPConnector(force_close=True)
        return aiohttp.ClientSession(connector=conn)

    async def start(self):
        if not self.bot_token:
            logger.info("Telegram未配置，跳过轮询")
            return
        self._session = self._create_session()
        self._running = True
        logger.info("Telegram轮询服务已启动")
        asyncio.ensure_future(self._register_commands())
        asyncio.ensure_future(self._poll_loop())

    async def stop(self):
        self._running = False
        if self._session:
            await self._session.close()

    async def _poll_loop(self):
        while self._running:
            try:
                await asyncio.wait_for(self._poll_once(), timeout=120)
            except asyncio.CancelledError:
                break
            except asyncio.TimeoutError:
                logger.debug("Telegram轮询超时（非预期卡死，重建session）")
                try:
                    await self._session.close()
                except Exception:
                    pass
                self._session = self._create_session()
                await asyncio.sleep(1)
            except aiohttp.ClientConnectionError as e:
                logger.debug(f"Telegram轮询连接断开（代理空闲断开）: {e}")
                await self._session.close()
                self._session = self._create_session()
                await asyncio.sleep(5)
            except Exception as e:
                logger.warning(f"Telegram轮询异常: {e}")
                try:
                    await self._session.close()
                except Exception:
                    pass
                self._session = self._create_session()
                await asyncio.sleep(5)

    async def _poll_once(self):
        url = f"https://api.telegram.org/bot{self.bot_token}/getUpdates"
        params = {
            "offset": self._offset,
            "timeout": 30,
            "allowed_updates": json.dumps(["callback_query", "message"]),
        }
        async with self._session.get(url, params=params, timeout=35, proxy=settings.PROXY_URL) as resp:
            result = await resp.json()
            if not result.get("ok"):
                return
            for update in result.get("result", []):
                self._offset = update["update_id"] + 1
                await self._handle_update(update)

    async def _handle_update(self, update: Dict[str, Any]):
        msg = update.get("message")
        if msg:
            chat_id = msg.get("chat", {}).get("id", self.chat_id)
            text = msg.get("text", "")
            if text.startswith("/"):
                await self._handle_command(chat_id, text)
                return
            # 非命令文字 → 检查是否有进行中的交互
            if chat_id in self._subscribe_sessions:
                await self._handle_subscribe_conversation(chat_id, text)
                return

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
            elif action == "delete_confirm":
                await self._handle_delete_confirm(cq_id, chat_id, message_id, *args)
            elif action == "undo_read":
                await self._handle_undo_read(cq_id, chat_id, message_id, *args)
            elif action == "toggle_undo":
                await self._handle_toggle_undo(cq_id, chat_id, message_id, *args)
            elif action == "confirm_undo":
                await self._handle_confirm_undo(cq_id, chat_id, message_id)
            elif action == "cancel_undo":
                await self._handle_cancel_undo(cq_id, chat_id, message_id)
            elif action == "undo_all":
                await self._handle_undo_all(cq_id, chat_id, message_id)
            elif action == "next_page":
                await self._handle_next_page(cq_id, chat_id, message_id, *args)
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

        # 用新风格重新生成AI摘要（优先读Redis缓存）
        items = raw.get("items", [])
        source = raw.get("source", "资讯")
        telegraph_url = raw.get("telegraph_url", "")
        skip_ai = bool(raw.get("skip_ai", False))

        cache_key = f"cache:ai:{sub_id}:{new_style}"
        cached = await redis_client.get_cache(cache_key)
        if cached and cached.get("content"):
            ai_summary = cached["content"]
            telegraph_url = cached.get("telegraph_url", telegraph_url)
            logger.info(f"\u6362\u98ce\u683c\u547d\u4e2d\u7f13\u5b58 new_style={new_style}")
        elif skip_ai:
            ai_summary = raw.get("ai_summary", "")
            logger.info(f"订阅自带内容，跳过AI换风格: {sub_id}")
        else:
            sub_type = raw.get("type", "news")
            items_text = ""
            if sub_type == "lingowhale":
                all_entries: list = []
                for item in items:
                    for grp in item.get("theme_groups") or []:
                        for e in grp.get("entries") or []:
                            all_entries.append(e)
                for i, e in enumerate(all_entries[:20]):
                    title = (e.get("title") or "").strip()
                    content = (e.get("content") or "").strip()
                    source_name_ = (e.get("source") or "").strip()
                    items_text += f"{i+1}. {title}"
                    if source_name_:
                        items_text += f" ({source_name_})"
                    if content:
                        items_text += f"\n   {content[:300]}"
                    items_text += "\n"
            else:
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
                "type": sub_type,
            }
            ai_result = await self.ai_service.generate_notification_content(context)
            ai_summary = ai_result.get("content", "") if ai_result.get("success") else ""

            if ai_summary:
                await redis_client.set_cache(cache_key, {
                    "content": ai_summary,
                    "telegraph_url": telegraph_url,
                }, ttl_until_midnight())
        header = f"\U0001f504 <b>{source}</b>（{new_style}风格）"
        footer = f"\U0001f517 <a href=\"{telegraph_url}\">\u67e5\u770b\u5168\u6587\u8be6\u60c5</a>" if telegraph_url else ""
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

        is_folo = any(item.get("entry_id") for item in raw.get("items", []))
        page_identifier = ""
        if is_folo:
            cursor_key = f"folo:page:{sub_id}:{message_id}"
            cursor_data = await redis_client.get_cache(cursor_key)
            if cursor_data:
                page_identifier = str(message_id)
        markup = self._build_keyboard(sub_id, new_style, is_folo=is_folo, page_identifier=page_identifier)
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

    # ------------------------------------------------------------------ #
    #  Folo undo-read callback handlers
    # ------------------------------------------------------------------ #

    async def _handle_undo_read(self, cq_id: str, chat_id: str, message_id: int, sub_id: str = ""):
        """撤销已读：展示条目选择列表"""
        if not sub_id:
            await self._answer_callback(cq_id, "无效订阅")
            return

        push_key = f"folo:push:{sub_id}:{message_id}"
        data = await redis_client.get_cache(push_key)
        if not data:
            await self._answer_callback(cq_id, "未找到可撤销的条目")
            return

        entry_ids = data.get("entry_ids", [])
        titles = data.get("titles", [])
        if not entry_ids:
            await self._answer_callback(cq_id, "没有可撤销的条目")
            return

        view_category = data.get("view_category")
        display_limit = 5 if view_category == "article" else 10
        total_available = len(entry_ids)
        display_count = min(total_available, display_limit)
        display_ids = entry_ids[:display_count]
        display_titles = titles[:display_count]
        extra = total_available - display_count
        if extra > 0:
            tail = f"\n...及其他 {extra} 条"
        else:
            tail = ""

        selected = [False] * len(display_ids)

        type_tag = f"（{'文章' if view_category == 'article' else view_category or '混合'} {display_count} 条）"
        text = f"\U0001f4dd <b>\u9009\u62e9\u8981\u64a4\u9500\u5df2\u8bfb\u7684\u5185\u5bb9{type_tag}\uff1a</b>\n\n"
        for i, title in enumerate(display_titles):
            text += f"\u2610 {i+1}. {title[:60]}\n"
        text += f"{tail}\n\n\u70b9\u51fb\u4e0b\u65b9\u6309\u94ae\u5207\u6362\u9009\u62e9\uff0c\u5b8c\u6210\u540e\u70b9\u51fb\u786e\u8ba4\u3002"

        keyboard = []
        row = []
        for i in range(display_count):
            row.append({"text": f"\u2610 {i+1}", "callback_data": f"toggle_undo:{i}"})
            if len(row) >= 3:
                keyboard.append(row)
                row = []
        if row:
            keyboard.append(row)
        keyboard.append([
            {"text": f"\u2705 \u5168\u90e8\u64a4\u9500 ({total_available})", "callback_data": "undo_all"},
            {"text": "\u2705 \u786e\u8ba4", "callback_data": "confirm_undo"},
        ])
        keyboard.append([
            {"text": "\u274c \u53d6\u6d88", "callback_data": "cancel_undo"},
        ])
        markup = {"inline_keyboard": keyboard}

        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        async with self._session.post(url, json={
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "reply_markup": markup,
        }, timeout=15, proxy=settings.PROXY_URL) as resp:
            result = await resp.json()
            if not result.get("ok"):
                await self._answer_callback(cq_id, "\u53d1\u9001\u5931\u8d25")
                return
            sel_msg_id = result["result"]["message_id"]

        session_key = f"folo:undo:session:{sel_msg_id}"
        entries = [{"id": eid, "title": t} for eid, t in zip(display_ids, display_titles)]
        await redis_client.set_cache(session_key, {
            "sub_id": sub_id,
            "orig_msg_id": message_id,
            "entries": entries,
            "selected": selected,
        }, 3600)

        await self._answer_callback(cq_id, "\u8bf7\u9009\u62e9\u8981\u64a4\u9500\u7684\u6761\u76ee")

    async def _handle_toggle_undo(self, cq_id: str, chat_id: str, message_id: int, index_str: str = ""):
        """切换条目的选择状态"""
        try:
            index = int(index_str)
        except (ValueError, IndexError):
            await self._answer_callback(cq_id, "\u65e0\u6548\u9009\u62e9")
            return

        session_key = f"folo:undo:session:{message_id}"
        session = await redis_client.get_cache(session_key)
        if not session:
            await self._answer_callback(cq_id, "\u4f1a\u8bdd\u5df2\u8fc7\u671f")
            return

        selected = session["selected"]
        if index < 0 or index >= len(selected):
            await self._answer_callback(cq_id, "\u65e0\u6548\u7d22\u5f15")
            return

        selected[index] = not selected[index]
        session["selected"] = selected
        await redis_client.set_cache(session_key, session, 3600)

        entries = session["entries"]
        text = "\U0001f4dd <b>\u9009\u62e9\u8981\u64a4\u9500\u5df2\u8bfb\u7684\u5185\u5bb9\uff1a</b>\n\n"
        for i, entry in enumerate(entries):
            status = "\u2611" if selected[i] else "\u2610"
            text += f"{status} {i+1}. {entry['title'][:60]}\n"
        text += "\n\u70b9\u51fb\u4e0b\u65b9\u6309\u94ae\u5207\u6362\u9009\u62e9\uff0c\u5b8c\u6210\u540e\u70b9\u51fb\u786e\u8ba4\u3002"

        keyboard = []
        row = []
        for i in range(len(entries)):
            status = "\u2611" if selected[i] else "\u2610"
            row.append({"text": f"{status} {i+1}", "callback_data": f"toggle_undo:{i}"})
            if len(row) >= 3:
                keyboard.append(row)
                row = []
        if row:
            keyboard.append(row)
        keyboard.append([
            {"text": "\u2705 \u786e\u8ba4", "callback_data": "confirm_undo"},
            {"text": "\u274c \u53d6\u6d88", "callback_data": "cancel_undo"},
        ])
        markup = {"inline_keyboard": keyboard}

        url = f"https://api.telegram.org/bot{self.bot_token}/editMessageText"
        async with self._session.post(url, json={
            "chat_id": chat_id,
            "message_id": message_id,
            "text": text,
            "parse_mode": "HTML",
            "reply_markup": markup,
        }, timeout=15, proxy=settings.PROXY_URL) as resp:
            await resp.json()

        await self._answer_callback(cq_id)

    async def _handle_confirm_undo(self, cq_id: str, chat_id: str, message_id: int):
        """确认撤销已读"""
        session_key = f"folo:undo:session:{message_id}"
        session = await redis_client.get_cache(session_key)
        if not session:
            await self._answer_callback(cq_id, "\u4f1a\u8bdd\u5df2\u8fc7\u671f")
            return

        selected = session.get("selected", [])
        entries = session.get("entries", [])
        selected_entries = [
            entries[i] for i in range(len(entries))
            if i < len(selected) and selected[i]
        ]

        if not selected_entries:
            await self._answer_callback(cq_id, "\u8bf7\u81f3\u5c11\u9009\u62e9\u4e00\u9879")
            return

        entry_ids = [entry["id"] for entry in selected_entries]
        success_count = await mark_folo_unread(entry_ids)

        orig_msg_id = session.get("orig_msg_id")
        sub_id = session.get("sub_id")
        if orig_msg_id and sub_id:
            push_key = f"folo:push:{sub_id}:{orig_msg_id}"
            stored = await redis_client.get_cache(push_key)
            if stored:
                unmarked_ids = {e["id"] for e in selected_entries}
                remaining_ids = []
                remaining_titles = []
                for eid, title in zip(stored.get("entry_ids", []), stored.get("titles", [])):
                    if eid not in unmarked_ids:
                        remaining_ids.append(eid)
                        remaining_titles.append(title)
                if remaining_ids:
                    stored["entry_ids"] = remaining_ids
                    stored["titles"] = remaining_titles
                    await redis_client.set_cache(push_key, stored, ttl_until_midnight())
                else:
                    await redis_client.redis.delete(push_key)

        await redis_client.redis.delete(session_key)

        await self._delete_message(chat_id, message_id)

        await self._answer_callback(
            cq_id,
            f"\u5df2\u64a4\u9500 {success_count}/{len(selected_entries)} \u6761"
        )

    async def _handle_cancel_undo(self, cq_id: str, chat_id: str, message_id: int):
        session_key = f"folo:undo:session:{message_id}"
        await redis_client.redis.delete(session_key)
        await self._delete_message(chat_id, message_id)
        await self._answer_callback(cq_id, "\u5df2\u53d6\u6d88")

    async def _handle_undo_all(self, cq_id: str, chat_id: str, message_id: int):
        """撤销本次推送抓取的全部条目（不限于展示的 10/5 条）"""
        session_key = f"folo:undo:session:{message_id}"
        session = await redis_client.get_cache(session_key)
        if not session:
            await self._answer_callback(cq_id, "\u4f1a\u8bdd\u5df2\u8fc7\u671f")
            return

        sub_id = session.get("sub_id")
        orig_msg_id = session.get("orig_msg_id")
        if not sub_id or not orig_msg_id:
            await self._answer_callback(cq_id, "\u65e0\u6548\u4f1a\u8bdd")
            return

        push_key = f"folo:push:{sub_id}:{orig_msg_id}"
        push_data = await redis_client.get_cache(push_key)
        if not push_data:
            await self._answer_callback(cq_id, "\u63a8\u9001\u6570\u636e\u5df2\u5931\u6548")
            return

        all_entry_ids = push_data.get("entry_ids", [])
        if not all_entry_ids:
            await self._answer_callback(cq_id, "\u6ca1\u6709\u53ef\u64a4\u9500\u7684\u6761\u76ee")
            return

        success_count = await mark_folo_unread(all_entry_ids)

        await redis_client.redis.delete(push_key)
        await redis_client.redis.delete(session_key)
        await self._delete_message(chat_id, message_id)
        await self._answer_callback(
            cq_id,
            f"\u5df2\u5168\u90e8\u64a4\u9500 {success_count}/{len(all_entry_ids)} \u6761"
        )

    async def _handle_next_page(self, cq_id: str, chat_id: str, message_id: int, sub_id: str = "", page_identifier: str = ""):
        """Next page: try per-page cache; on miss do fetch+AI+telegraph directly and editMessageText.
        Bypasses /api/v1/subscriptions/{id}/trigger so we don't re-run the full pipeline."""
        if not sub_id or not page_identifier:
            await self._answer_callback(cq_id, "\u65e0\u6548\u53c2\u6570")
            return

        state_key = f"folo:page:{sub_id}:{page_identifier}:state"
        state = await redis_client.get_cache(state_key)
        if not state:
            await self._answer_callback(cq_id, "\u5df2\u5230\u6700\u540e\u4e00\u9875")
            return

        next_cursor = state.get("next_cursor")
        if not next_cursor:
            await self._answer_callback(cq_id, "\u6ca1\u6709\u66f4\u591a\u5185\u5bb9")
            return

        await self._answer_callback(cq_id, "\u6b63\u5728\u52a0\u8f7d\u4e0b\u4e00\u9875...")

        current_page_num = state.get("page_num", 1)
        next_page_num = current_page_num + 1
        page_cache_key = f"folo:page:{sub_id}:{page_identifier}:{next_page_num}"

        cached = await redis_client.get_cache(page_cache_key)
        if cached and cached.get("items"):
            items = cached["items"]
            ai_summary = cached.get("ai_summary", "")
            telegraph_url = cached.get("telegraph_url", "")
            new_next_cursor = cached.get("cursor")
            view_category = state.get("view_category", "default")
        else:
            folo_token = state.get("folo_token") or settings.FOLO_TOKEN
            folo_view = state.get("view", 0)
            view_category = SubscriptionService.FOLO_VIEW_CATEGORY.get(folo_view, "default")

            folo_limit = state.get("folo_limit")
            if folo_limit is not None:
                try:
                    limit = int(folo_limit)
                except (ValueError, TypeError):
                    limit = None
            else:
                limit = None

            if limit is None:
                if view_category == "article":
                    limit = 5
                elif view_category == "audio":
                    limit = 1
                else:
                    limit = 50

            result = await self.content_fetcher.fetch_folo_timeline(
                token=folo_token, limit=limit, view=folo_view,
                unread_only=True, cursor=next_cursor, required_unread=limit,
            )
            if not result.get("success"):
                err_msg = result.get("error", "\u672a\u77e5\u9519\u8bef")
                await self._answer_callback(cq_id, f"\u52a0\u8f7d\u5931\u8d25: {err_msg}")
                return
            items = result.get("items", [])
            new_next_cursor = result.get("next_cursor")
            if not items:
                await self._answer_callback(cq_id, "\u5df2\u5230\u6700\u540e\u4e00\u9875")
                return

            source_name = state.get("name", "Folo \u65f6\u95f4\u7ebf")
            ai_style = state.get("ai_style", "normal")
            context = {
                "data": {"items": items, "source": source_name, "folo_view_category": view_category},
                "subscription_name": source_name,
                "ai_style": ai_style,
                "type": "folo",
            }
            ai_result = await self.ai_service.generate_notification_content(context)
            ai_summary = ai_result.get("content", "") if ai_result.get("success") else ""
            telegraph_url = await self.notification_service._create_telegraph_page(
                items, source_name, ai_summary, is_folo=True,
            )

            await redis_client.set_cache(page_cache_key, {
                "items": items,
                "ai_summary": ai_summary,
                "telegraph_url": telegraph_url,
                "cursor": new_next_cursor,
            }, ttl_until_midnight())

        await redis_client.set_cache(state_key, {
            **state,
            "page_num": next_page_num,
            "next_cursor": new_next_cursor,
        }, ttl_until_midnight())

        source_name = state.get("name", "Folo \u65f6\u95f4\u7ebf")
        ai_style = state.get("ai_style", "normal")
        text = _build_folo_message_text(source_name, len(items), ai_summary, telegraph_url)

        has_more = bool(new_next_cursor)
        markup = self._build_keyboard(
            sub_id, ai_style, is_folo=True,
            page_identifier=page_identifier if has_more else "",
        )

        url = f"https://api.telegram.org/bot{self.bot_token}/editMessageText"
        async with self._session.post(url, json={
            "chat_id": chat_id,
            "message_id": message_id,
            "text": text[:4096],
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
            "reply_markup": markup,
        }, timeout=15, proxy=settings.PROXY_URL) as resp:
            edit_result = await resp.json()
            if edit_result.get("ok"):
                logger.info(f"\u6362\u9875\u6210\u529f page={next_page_num} msg_id={message_id}")
            else:
                logger.warning(f"\u6362\u9875\u7f16\u8f91\u5931\u8d25: {edit_result}")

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

    def _build_keyboard(self, sub_id: str, style: str = "normal", is_folo: bool = False, page_identifier: str = "") -> Dict:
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

    async def _answer_callback(self, cq_id: str, text: Optional[str] = None):
        """回复callback query（显示提示）"""
        payload = {"callback_query_id": cq_id}
        if text:
            payload["text"] = text
            payload["show_alert"] = False
        url = f"https://api.telegram.org/bot{self.bot_token}/answerCallbackQuery"
        async with self._session.post(url, json=payload, timeout=10, proxy=settings.PROXY_URL) as resp:
            await resp.json()

    async def _edit_message(self, chat_id: int, message_id: int, text: str, remove_keyboard: bool = True):
        """编辑已有消息，可选移除键盘"""
        payload = {
            "chat_id": chat_id,
            "message_id": message_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if remove_keyboard:
            payload["reply_markup"] = {"inline_keyboard": []}
        url = f"https://api.telegram.org/bot{self.bot_token}/editMessageText"
        async with self._session.post(url, json=payload, timeout=15, proxy=settings.PROXY_URL) as resp:
            await resp.json()

    async def _delete_message(self, chat_id, message_id):
        url = f"https://api.telegram.org/bot{self.bot_token}/deleteMessage"
        async with self._session.post(url, json={
            "chat_id": chat_id,
            "message_id": message_id,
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

    # ------------------------------------------------------------------ #
    #  Telegram slash command handlers
    # ------------------------------------------------------------------ #

    async def _handle_command(self, chat_id: int, raw: str):
        parts = raw.strip().split()
        cmd = parts[0].lower()
        args = parts[1:]

        handlers = {
            "/help":     self._cmd_help,
            "/list":     self._cmd_list,
            "/status":   self._cmd_status,
            "/trigger":  self._cmd_trigger,
            "/delete":   self._cmd_delete,
            "/retry":    self._cmd_retry,
            "/history":  self._cmd_history,
            "/rag":      self._cmd_rag,
            "/health":   self._cmd_health,
            "/subscribe": self._cmd_subscribe,
            "/addrss":    self._cmd_add_rss,
        }
        handler = handlers.get(cmd)
        if handler:
            await handler(chat_id, args)
        else:
            await self._send_text(chat_id, f"未知命令: {cmd}\n/help 查看所有命令")

    async def _call_api(self, method: str, path: str, body: dict = None) -> dict:
        api_key = settings.API_KEYS[0] if settings.API_KEYS else ""
        url = f"{settings.API_BASE_URL}{path}"
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers[settings.API_KEY_HEADER] = api_key
        async with self._session.request(method, url, json=body, headers=headers, timeout=30, proxy=settings.PROXY_URL) as resp:
            # 204 No Content 等无body响应，返回空字典
            text = await resp.text()
            if not text:
                return {}
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                return {"detail": text}

    async def _register_commands(self):
        """注册 Bot 命令菜单（输入 / 时自动弹出）"""
        try:
            commands = [
                {"command": "list",     "description": "列出所有订阅"},
                {"command": "trigger",  "description": "触发订阅  /trigger <id>"},
                {"command": "status",   "description": "订阅详情  /status <id>"},
                {"command": "delete",   "description": "删除订阅  /delete <id>"},
                {"command": "retry",    "description": "重试订阅  /retry <id>"},
                {"command": "health",   "description": "服务状态"},
                {"command": "history",  "description": "最近推送记录"},
                {"command": "rag",      "description": "查询历史  /rag <问题>"},
                {"command": "subscribe","description": "创建订阅  /subscribe <名称>"},
                {"command": "addrss",   "description": "快捷加RSS  /addrss <链接> [名称] [条数]"},
                {"command": "help",     "description": "所有命令说明"},
            ]
            url = f"https://api.telegram.org/bot{self.bot_token}/setMyCommands"
            async with self._session.post(url, json={"commands": commands},
                                          timeout=10, proxy=settings.PROXY_URL) as resp:
                result = await resp.json()
                if result.get("ok"):
                    logger.info("Telegram Bot 命令菜单注册成功")
                else:
                    logger.warning(f"Telegram 命令注册失败: {result}")
        except Exception as e:
            logger.warning(f"Telegram 命令注册异常: {e}")

    async def _send_text(self, chat_id: int, text: str):
        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        async with self._session.post(url, json={
            "chat_id": chat_id, "text": text, "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }, timeout=15, proxy=settings.PROXY_URL) as resp:
            await resp.json()

    async def _send_text_with_return(self, chat_id: int, text: str) -> int:
        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        async with self._session.post(url, json={
            "chat_id": chat_id, "text": text, "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }, timeout=15, proxy=settings.PROXY_URL) as resp:
            result = await resp.json()
            if result.get("ok"):
                return result["result"]["message_id"]
            raise RuntimeError(f"sendMessage failed: {result}")

    async def _cmd_help(self, chat_id: int, args: list):
        lines = [
            "<b>\u53ef\u7528\u547d\u4ee4\uff1a</b>",
            "",
            "/list \u2014 \u5217\u51fa\u6240\u6709\u8ba2\u9605",
            "/status &lt;id&gt; \u2014 \u8ba2\u9605\u8be6\u60c5",
            "/trigger &lt;id&gt; \u2014 \u89e6\u53d1\u8ba2\u9605",
            "/delete &lt;id&gt; \u2014 \u5220\u9664\u8ba2\u9605",
            "/retry &lt;id&gt; \u2014 \u91cd\u8bd5\u8ba2\u9605",
            "/history \u2014 \u6700\u8fd1\u63a8\u9001\u8bb0\u5f55",
            "/rag &lt;\u95ee\u9898&gt; \u2014 \u67e5\u8be2\u5386\u53f2\u5185\u5bb9",
            "/health \u2014 \u670d\u52a1\u72b6\u6001",
            "/subscribe &lt;\u540d\u79f0&gt; \u2014 \u521b\u5efa\u8ba2\u9605",
            "/addrss &lt;\u94fe\u63a5&gt; [\u540d\u79f0] [\u6761\u6570] \u2014 \u5feb\u6377\u52a0 RSS \u8ba2\u9605",
            "/help \u2014 \u6b64\u5e2e\u52a9",
        ]
        await self._send_text(chat_id, "\n".join(lines))

    TYPE_DISPLAY = {
        "news": "news",
        "folo": "folo",
        "lingowhale": "语鲸日报",
        "weather": "weather",
        "stock": "stock",
        "reminder": "reminder",
        "monitoring": "monitoring",
        "data_sync": "data_sync",
        "rss": "RSS订阅",
        "custom": "custom",
    }

    async def _cmd_list(self, chat_id: int, args: list):
        data = await self._call_api("GET", "/api/v1/subscriptions/")
        items = data.get("items", [])
        if not items:
            await self._send_text(chat_id, "\u6682\u65e0\u8ba2\u9605\u3002")
            return
        lines = [f"<b>\u8ba2\u9605\u5217\u8868</b> (共 {data['total']} \u6761)\n"]
        for s in items:
            sid = s["id"]
            name = s["name"]
            sub_type_raw = s.get("type", "?")
            sub_type = self.TYPE_DISPLAY.get(sub_type_raw, sub_type_raw)
            style = s.get("ai_style", "normal")
            status = s.get("status", "unknown")
            lines.append(f"\u2022 <b>{name}</b>\n  ID: {sid}\n  {sub_type} | {style} | {status}")
        await self._send_text(chat_id, "\n".join(lines))

    async def _cmd_status(self, chat_id: int, args: list):
        if not args:
            await self._send_text(chat_id, "\u7528\u6cd5\uff1a/status &lt;\u8ba2\u9605ID&gt;")
            return
        data = await self._call_api("GET", f"/api/v1/subscriptions/{args[0]}")
        if "detail" in data:
            await self._send_text(chat_id, f"\u8ba2\u9605\u4e0d\u5b58\u5728: {data['detail']}")
            return
        raw_type = data.get('type', '?')
        type_display = self.TYPE_DISPLAY.get(raw_type, raw_type)
        cron = data.get("cron_expression")
        cron_display = cron or "无"
        status = data.get('status', '?')
        lines = [
            f"<b>{data.get('name', '')}</b>",
            f"ID: {data['id']}",
            f"Status: {status}",
            f"Type: {type_display}",
            f"Style: {data.get('ai_style', 'normal')}",
            f"Cron: {cron_display}",
            f"Retry: {data.get('retry_count', 0)}/{data.get('max_retries', 3)}",
            f"Created: {data.get('created_at', '')[:10]}",
        ]
        config = data.get("config", {})
        if raw_type == "folo":
            folo_limit = config.get("folo_limit")
            folo_view_raw = config.get("folo_view")
            view_names = {
                -1: "全部", 0: "文章", 1: "社交", 2: "图片", 3: "视频", 4: "音频", 5: "通知"
            }
            if folo_view_raw is not None:
                try:
                    view_int = int(folo_view_raw)
                except (ValueError, TypeError):
                    view_int = None
                view_name = view_names.get(view_int, folo_view_raw) if view_int is not None else folo_view_raw
                lines.append(f"View: {view_name}")
            if folo_limit is not None:
                lines.append(f"Limit: {folo_limit}")
        elif raw_type == "lingowhale":
            lw_limit = config.get("lingowhale_limit")
            if lw_limit is not None:
                lines.append(f"期数: {lw_limit}")
        if status in ("failed", "retrying", "cancelled"):
            detail = await self._call_api("GET", f"/api/v1/subscriptions/{args[0]}/status")
            err = detail.get("status", {}).get("error") or detail.get("status", {}).get("reason")
            if err:
                lines.append(f"Error: {err}")
        await self._send_text(chat_id, "\n".join(lines))

    async def _cmd_trigger(self, chat_id: int, args: list):
        if not args:
            await self._send_text(chat_id, "\u7528\u6cd5\uff1a/trigger &lt;\u8ba2\u9605ID&gt;")
            return
        data = await self._call_api("POST", f"/api/v1/subscriptions/{args[0]}/trigger")
        msg = data.get("message") or data.get("detail", "\u89e6\u53d1\u5931\u8d25")
        await self._send_text(chat_id, f"{msg}")

    async def _cmd_delete(self, chat_id: int, args: list):
        if not args:
            await self._send_text(chat_id, "\u7528\u6cd5\uff1a/delete &lt;\u8ba2\u9605ID&gt;")
            return
        sub_id = args[0]
        # 先查订阅名称用于显示
        data = await self._call_api("GET", f"/api/v1/subscriptions/{sub_id}")
        if "detail" in data:
            await self._send_text(chat_id, f"\u67e5\u8be2\u5931\u8d25: {data['detail']}")
            return
        name = data.get("name", sub_id)
        markup = {"inline_keyboard": [[
            {"text": "\u2705 \u786e\u8ba4\u5220\u9664", "callback_data": f"delete_confirm:yes:{sub_id}"},
            {"text": "\u274c \u53d6\u6d88", "callback_data": f"delete_confirm:no:{sub_id}"},
        ]]}
        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        async with self._session.post(url, json={
            "chat_id": chat_id,
            "text": f"\u786e\u5b9a\u8981\u5220\u9664\u8ba2\u9605 <b>{name}</b> \u5417\uff1f",
            "parse_mode": "HTML",
            "reply_markup": markup,
            "disable_web_page_preview": True,
        }, timeout=15, proxy=settings.PROXY_URL) as resp:
            await resp.json()

    async def _handle_delete_confirm(self, cq_id: str, chat_id: str, message_id: int, action: str = "", sub_id: str = ""):
        if action == "yes":
            data = await self._call_api("DELETE", f"/api/v1/subscriptions/{sub_id}")
            if "detail" in data:
                await self._edit_message(chat_id, message_id, f"\u5220\u9664\u5931\u8d25: {data['detail']}")
            else:
                await self._edit_message(chat_id, message_id, f"\u2705 \u5df2\u5220\u9664\u8ba2\u9605")
        else:
            await self._edit_message(chat_id, message_id, f"\u5df2\u53d6\u6d88\u5220\u9664")
        await self._answer_callback(cq_id)

    async def _cmd_retry(self, chat_id: int, args: list):
        if not args:
            await self._send_text(chat_id, "\u7528\u6cd5\uff1a/retry &lt;\u8ba2\u9605ID&gt;")
            return
        data = await self._call_api("POST", f"/api/v1/subscriptions/{args[0]}/retry")
        msg = data.get("message") or data.get("detail", "\u91cd\u8bd5\u5931\u8d25")
        await self._send_text(chat_id, f"{msg}")

    async def _cmd_history(self, chat_id: int, args: list):
        data = await self._call_api("GET", "/api/v1/history/?page_size=10")
        items = data.get("items", [])
        if not items:
            await self._send_text(chat_id, "\u6682\u65e0\u63a8\u9001\u8bb0\u5f55\u3002")
            return
        lines = [f"<b>\u6700\u8fd1\u63a8\u9001</b> (共 {data['total']} \u6761)\n"]
        for h in items:
            source = h.get("source", "?")
            date = h.get("created_at", "")[:16]
            sid = h.get("subscription_id", "")
            ai = h.get("ai_summary", "")[:60]
            lines.append(f"\u2022 [{date}] <b>{source}</b> [{sid}]")
            if ai:
                lines.append(f"  {ai}...")
        await self._send_text(chat_id, "\n".join(lines))

    async def _cmd_rag(self, chat_id: int, args: list):
        if not args:
            await self._send_text(chat_id, "\u7528\u6cd5\uff1a/rag &lt;\u95ee\u9898&gt;\n\u4f8b\u5982\uff1a/rag \u6628\u5929\u79d1\u6280\u5708\u6709\u4ec0\u4e48\u5927\u65b0\u95fb")
            return
        question = " ".join(args)
        try:
            msg_id = await self._send_text_with_return(chat_id, "\U0001F50D \u6b63\u5728\u641c\u7d22\u5386\u53f2\u8bb0\u5f55...")
        except Exception as e:
            logger.warning(f"RAG\u8fdb\u5ea6\u6d88\u606f\u53d1\u9001\u5931\u8d25: {e}")
            msg_id = None
        try:
            data = await self._call_api("POST", "/api/v1/rag/query", {"question": question, "top_k": 10})
            answer = data.get("answer", "\u67e5\u8be2\u5931\u8d25")
            sources = data.get("sources", [])
            lines = [f"<b>RAG \u67e5\u8be2\u7ed3\u679c</b>\n", answer]
            if sources:
                source_names = [s['source'] for s in sources if s.get('source')]
                if source_names:
                    lines.append(f"\n\u6765\u6e90: {', '.join(dict.fromkeys(source_names))}")
                lines.append(f"Token: {data.get('tokens_used', 0)}")
            text = "\n".join(lines)
            if msg_id:
                await self._edit_message(chat_id, msg_id, text)
            else:
                await self._send_text(chat_id, text)
        except Exception as e:
            error_text = f"\u67e5\u8be2\u5931\u8d25: {e}"
            if msg_id:
                await self._edit_message(chat_id, msg_id, error_text)
            else:
                await self._send_text(chat_id, error_text)

    async def _cmd_health(self, chat_id: int, args: list):
        data = await self._call_api("GET", "/api/v1/health/")
        status = data.get("status", "unknown")
        redis_ok = data.get("redis_connected", False)
        queues = data.get("queue_status", {})
        uptime = data.get("uptime", 0)
        hours = int(uptime // 3600)
        minutes = int((uptime % 3600) // 60)
        lines = [
            f"<b>\u670d\u52a1\u72b6\u6001</b>",
            f"\u72b6\u6001: {status}",
            f"Redis: {'✅' if redis_ok else '❌'}",
            f"\u8ba2\u9605\u961f\u5217: {queues.get('subscription_queue', 0)}",
            f"\u901a\u77e5\u961f\u5217: {queues.get('notification_queue', 0)}",
            f"\u8fd0\u884c\u65f6\u95f4: {hours}h{minutes}m",
        ]
        await self._send_text(chat_id, "\n".join(lines))

    async def _cmd_add_rss(self, chat_id: int, args: list):
        """快捷创建 RSS 订阅：/addrss <Feed链接> [名称] [条数]"""
        if not args:
            await self._send_text(chat_id,
                "用法：/addrss &lt;Feed链接&gt; [名称] [条数]\n"
                "• Feed链接：完整 URL，或 RSSHub 路由路径（自动拼服务器 RSSHUB_BASE_URL）\n"
                "• 名称：可选，默认用 feed 标题\n"
                "• 条数：可选 1-50，默认 10\n"
                "示例：/addrss https://rsshub.002724.xyz:16666/v2ex/topics/latest V2EX 5")
            return
        raw = args[0].strip()
        rest = args[1:]
        limit = 10
        if rest and rest[-1].isdigit():
            n = int(rest[-1])
            if 1 <= n <= 50:
                limit = n
                rest = rest[:-1]
        name = " ".join(rest).strip()
        if raw.startswith(("http://", "https://")):
            feed_url = raw
        else:
            feed_url = f"{settings.RSSHUB_BASE_URL.rstrip('/')}/{raw.lstrip('/')}"
        await self._send_text(chat_id, f"正在校验 Feed：{html.escape(feed_url[:80], quote=False)}…")
        check = await fetch_rss_feed(feed_url, limit=3)
        if not check.get("success"):
            await self._send_text(chat_id,
                f"Feed 校验失败，不创建：{html.escape(str(check.get('error', ''))[:150], quote=False)}")
            return
        if not name:
            name = check.get("feed_title") or feed_url
        body = {
            "name": name[:100],
            "type": "rss",
            "config": {"feed_url": feed_url, "rss_limit": limit},
            "notification_method": "telegram",
            "ai_style": "normal",
        }
        data = await self._call_api("POST", "/api/v1/subscriptions/", body)
        if "detail" in data:
            await self._send_text(chat_id, f"创建失败: {html.escape(str(data['detail'])[:150], quote=False)}")
            return
        sid = data.get("id", "")
        await self._call_api("POST", f"/api/v1/subscriptions/{sid}/trigger")
        await self._send_text(chat_id,
            "✅ <b>RSS订阅已创建并触发首次抓取</b>\n\n"
            f"名称: {html.escape(name[:100], quote=False)}\n"
            f"Feed: {html.escape(feed_url[:120], quote=False)}\n"
            f"每轮: {limit} 条\n"
            f"ID: <code>{sid}</code>\n\n"
            f"/trigger {sid} 手动再抓\n"
            "/list 查看列表")

    async def _cmd_subscribe(self, chat_id: int, args: list):
        """启动交互式创建订阅（一步步问参数）"""
        self._subscribe_sessions[chat_id] = {"step": "ask_name", "data": {}}
        await self._send_text(chat_id,
            "<b>\u521b\u5efa\u8ba2\u9605</b>\n\n"
            "\u8bf7\u8f93\u5165\u8ba2\u9605\u540d\u79f0\uff1a")

    async def _handle_subscribe_conversation(self, chat_id: int, text: str):
        session = self._subscribe_sessions.get(chat_id)
        if not session:
            return

        step = session["step"]

        if step == "ask_name":
            session["data"]["name"] = text.strip()
            session["step"] = "ask_type"
            await self._send_text(chat_id,
                "<b>\u521b\u5efa\u8ba2\u9605</b>\n\n"
                "\u8bf7\u8f93\u5165\u8ba2\u9605\u7c7b\u578b\uff1a\n"
                "news  (\u65b0\u95fb\u8ba2\u9605\uff0c\u9ed8\u8ba4\u77e5\u4e4e\u70ed\u699c)\n"
                "folo  (Folo RSS \u65f6\u95f4\u7ebf)\n"
                "rss  (通用 RSS 订阅，RSSHub / 任意源)\n"
                "weather  (\u5929\u6c14)\n"
                "stock  (\u80a1\u7968)\n"
                "reminder  (\u63d0\u9192)\n"
                "custom  (\u81ea\u5b9a\u4e49)\n\n"
                "\u56de\u590d\u4e00\u4e2a\u7c7b\u578b\u540d\u79f0\uff0c\u6216\u76f4\u63a5\u56de\u590d 1-7")

        elif step == "ask_type":
            type_map = {"1": "news", "2": "folo", "3": "weather", "4": "stock", "5": "reminder", "6": "custom", "7": "rss"}
            t = type_map.get(text.strip(), text.strip().lower())
            if t not in ("news", "folo", "weather", "stock", "reminder", "custom", "rss"):
                await self._send_text(chat_id, "\u65e0\u6548\u7c7b\u578b\uff0c\u8bf7\u56de\u590d\uff1anews / folo / weather / stock / reminder / custom / rss")
                return
            session["data"]["type"] = t
            if t == "reminder":
                session["data"]["ai_style"] = "normal"
                session["step"] = "ask_notification"
                await self._send_text(chat_id,
                    "<b>\u521b\u5efa\u8ba2\u9605</b>\n\n"
                    "\u8bf7\u9009\u62e9\u901a\u77e5\u65b9\u5f0f\uff1a\n"
                    "telegram \u2014 \u63a8\u9001\u5230\u6b64\u804a\u5929\uff08\u63a8\u8350\uff09\n"
                    "webhook \u2014 HTTP \u56de\u8c03\n\n"
                    "\u56de\u590d telegram \u6216 webhook\uff0c\u6216\u76f4\u63a5\u56de\u590d 1 \u6216 2")
            elif t == "news":
                session["step"] = "ask_news_source"
                await self._send_text(chat_id,
                    "<b>\u9009\u62e9\u65b0\u95fb\u6765\u6e90</b>\n\n"
                    "1 \u2014 zhihu_hotlist (\u77e5\u4e4e\u70ed\u699c)\n"
                    "2 \u2014 lingowhale_daily (\u8bed\u9cb8\u65e5\u62a5)\n\n"
                    "\u56de\u590d\u6570\u5b57 1-2")
            else:
                session["step"] = "ask_style"
                await self._send_text(chat_id,
                    "<b>\u521b\u5efa\u8ba2\u9605</b>\n\n"
                    "\u8bf7\u9009\u62e9 AI \u7b80\u62a5\u98ce\u683c\uff1a\n"
                    "normal \u2014 \u6807\u51c6\u7b80\u62a5\uff08\u9ed8\u8ba4\uff09\n"
                    "concise \u2014 \u6781\u7b80\u901f\u89c8\n"
                    "detailed \u2014 \u6df1\u5ea6\u5206\u6790\n"
                    "humorous \u2014 \u5e7d\u9ed8\u8bc4\u8bba\n\n"
                    "\u56de\u590d\u4e00\u4e2a\u98ce\u683c\u540d\u79f0\uff0c\u6216\u76f4\u63a5\u56de\u590d 1-4")

        elif step == "ask_news_source":
            source_map = {"1": "zhihu_hotlist", "2": "lingowhale_daily"}
            s = source_map.get(text.strip())
            if not s:
                await self._send_text(chat_id, "\u65e0\u6548\u9009\u62e9\uff0c\u8bf7\u56de\u590d 1 \u6216 2")
                return
            session["data"]["news_source"] = s
            session["step"] = "ask_style"
            await self._send_text(chat_id,
                "<b>\u521b\u5efa\u8ba2\u9605</b>\n\n"
                "\u8bf7\u9009\u62e9 AI \u7b80\u62a5\u98ce\u683c\uff1a\n"
                "normal \u2014 \u6807\u51c6\u7b80\u62a5\uff08\u9ed8\u8ba4\uff09\n"
                "concise \u2014 \u6781\u7b80\u901f\u89c8\n"
                "detailed \u2014 \u6df1\u5ea6\u5206\u6790\n"
                "humorous \u2014 \u5e7d\u9ed8\u8bc4\u8bba\n\n"
                "\u56de\u590d\u4e00\u4e2a\u98ce\u683c\u540d\u79f0\uff0c\u6216\u76f4\u63a5\u56de\u590d 1-4")

        elif step == "ask_style":
            style_map = {"1": "normal", "2": "concise", "3": "detailed", "4": "humorous"}
            s = style_map.get(text.strip(), text.strip().lower())
            if s not in ("normal", "concise", "detailed", "humorous"):
                await self._send_text(chat_id, "\u65e0\u6548\u98ce\u683c\uff0c\u8bf7\u56de\u590d\uff1anormal / concise / detailed / humorous")
                return
            session["data"]["ai_style"] = s
            session["step"] = "ask_notification"
            await self._send_text(chat_id,
                "<b>\u521b\u5efa\u8ba2\u9605</b>\n\n"
                "\u8bf7\u9009\u62e9\u901a\u77e5\u65b9\u5f0f\uff1a\n"
                "telegram \u2014 \u63a8\u9001\u5230\u6b64\u804a\u5929\uff08\u63a8\u8350\uff09\n"
                "webhook \u2014 HTTP \u56de\u8c03\n\n"
                "\u56de\u590d telegram \u6216 webhook\uff0c\u6216\u76f4\u63a5\u56de\u590d 1 \u6216 2")

        elif step == "ask_notification":
            noti_map = {"1": "telegram", "2": "webhook"}
            n = noti_map.get(text.strip(), text.strip().lower())
            if n not in ("telegram", "webhook"):
                await self._send_text(chat_id, "\u65e0\u6548\u9009\u62e9\uff0c\u8bf7\u56de\u590d\uff1atelegram \u6216 webhook")
                return
            session["data"]["notification_method"] = n

            if session["data"].get("type") == "reminder":
                session["step"] = "ask_reminder_message"
                await self._send_text(chat_id,
                    "<b>\u521b\u5efa\u63d0\u9192\u8ba2\u9605</b> \u2014 \u6b65\u9aa4 5/6\n\n"
                    "\u8bf7\u8f93\u5165\u63d0\u9192\u5185\u5bb9\uff1a\n"
                    "\u4f8b\u5982\uff1a\u4e0b\u73ed\u53d6\u5feb\u9012\u3001\u660e\u5929\u5f00\u4f1a\u5e26\u7b14\u8bb0\u672c")
                return

            if session["data"].get("type") == "rss":
                session["step"] = "ask_rss_feed"
                await self._send_text(chat_id,
                    "<b>创建 RSS 订阅</b>\n\n"
                    "请输入 Feed 地址（二选一）：\n"
                    "• 完整 URL，如 https://rsshub.002724.xyz:16666/v2ex/topics/latest\n"
                    "• RSSHub 路由路径，如 v2ex/topics/latest（自动拼接服务器 RSSHUB_BASE_URL）\n"
                    "• 任意 RSS/Atom 地址均可")
                return

            if session["data"].get("type") == "folo":
                session["step"] = "ask_folo_view"
                await self._send_text(chat_id,
                    "<b>\u521b\u5efa Folo \u8ba2\u9605</b>\n\n"
                    "\u8bf7\u9009\u62e9\u8ba2\u9605\u7684\u5185\u5bb9\u7c7b\u578b\uff1a\n"
                    "all \u2014 \u5168\u90e8\uff08\u9ed8\u8ba4\uff09\n"
                    "articles \u2014 \u6587\u7ae0\n"
                    "social \u2014 \u793e\u4ea4\u52a8\u6001\n"
                    "pictures \u2014 \u56fe\u7247\n"
                    "videos \u2014 \u89c6\u9891\n"
                    "audios \u2014 \u97f3\u9891\n"
                    "notifications \u2014 \u901a\u77e5\n\n"
                    "\u56de\u590d\u4e00\u4e2a\u7c7b\u578b\u540d\u79f0\uff0c\u6216\u76f4\u63a5\u56de\u590d 1-7")
                return

            if session["data"].get("type") == "lingowhale" or session["data"].get("news_source") == "lingowhale_daily":
                session["step"] = "ask_lingowhale_limit"
                await self._send_text(chat_id,
                    "<b>\u521b\u5efa\u8bed\u9cb8\u8ba2\u9605</b>\n\n"
                    "\u6bcf\u6b21\u63a8\u9001\u8981\u5305\u542b\u591a\u5c11\u671f\u65e5\u62a5\uff1f\n"
                    "1 \u2014 \u4ec5\u4eca\u65e5 1 \u671f\uff08\u9ed8\u8ba4\uff09\n"
                    "3 \u2014 \u8fd1 3 \u671f\n"
                    "7 \u2014 \u8fd1 7 \u671f\n"
                    "0 \u2014 \u5168\u90e8\u5386\u53f2\u65e5\u62a5\n\n"
                    "\u9700\u8981\u4f7f\u7528\u670d\u52a1\u5668\u9ed8\u8ba4 token \u4e0e b-id\uff0c\u8bf7\u786e\u8ba4\u5728 .env \u4e2d\u5df2\u914d\u7f6e LINGOWHALE_*\u3002\n"
                    "\u8fd8\u672a\u914d\u7f6e\u53ef\u8df3\u8fc7\uff0c\u540e\u7eed\u8c03\u7528 POST /api/v1/lingowhale/credentials \u52a8\u6001\u4e0a\u4f20\u3002\n\n"
                    "\u56de\u590d\u6570\u5b57 0-30\uff0c\u6216\u76f4\u63a5\u56de\u590d 1")
                return

            await self._ask_schedule(chat_id, session)

        elif step == "ask_reminder_message":
            session["data"]["reminder_message"] = text.strip()
            session["step"] = "ask_reminder_schedule"
            await self._send_text(chat_id,
                "<b>\u521b\u5efa\u63d0\u9192\u8ba2\u9605</b> \u2014 \u6b65\u9aa4 6/6\n\n"
                "\u8bf7\u9009\u62e9\u89e6\u53d1\u65b9\u5f0f\uff1a\n"
                "1 \u2014 \u624b\u52a8\u89e6\u53d1\uff08\u9700\u8981\u65f6\u7528 /trigger\uff09\n"
                "2 \u2014 \u6bcf\u5929\u5b9a\u65f6\uff08\u6bcf\u5929\u56fa\u5b9a\u65f6\u95f4\u63a8\u9001\uff09\n"
                "3 \u2014 \u81ea\u5b9a\u4e49 Cron\uff08\u7cbe\u786e\u63a7\u5236\u89e6\u53d1\u65f6\u95f4\uff09\n"
                "4 \u2014 \u6307\u5b9a\u65f6\u95f4\u6267\u884c\u4e00\u6b21\uff08\u5230\u65f6\u95f4\u81ea\u52a8\u89e6\u53d1\uff09\n\n"
                "\u56de\u590d 1\u30012\u30013 \u6216 4")

        elif step == "ask_reminder_schedule":
            choice = text.strip()
            if choice == "1":
                session["data"]["cron_expression"] = None
                await self._create_subscription(chat_id, session)
            elif choice == "2":
                session["step"] = "ask_daily_time"
                await self._send_text(chat_id,
                    "\u8bf7\u8f93\u5165\u6bcf\u5929\u51e0\u70b9\u89e6\u53d1\uff1f\n"
                    "\u683c\u5f0f\uff1aHH:MM\uff08\u4f8b\u5982 09:00\uff09")
            elif choice == "3":
                session["step"] = "ask_cron_expr"
                await self._send_text(chat_id,
                    "\u8bf7\u8f93\u5165 Cron \u8868\u8fbe\u5f0f\uff1a\n"
                    "\u4f8b\u5982\uff1a30 9 * * 1-5 \u2014 \u5de5\u4f5c\u65e5 9:30\n"
                    "\u5728\u7ebf\u751f\u6210\u5de5\u5177\uff1ahttps://crontab.guru")
            elif choice == "4":
                session["step"] = "ask_reminder_datetime"
                await self._send_text(chat_id,
                    "\u8bf7\u8f93\u5165\u6267\u884c\u65f6\u95f4\uff1a\n"
                    "\u683c\u5f0f\uff1aMM-DD HH:MM\uff08\u4f8b\u5982 05-27 15:30\uff09\n"
                    "\u4eca\u5929\u65e5\u671f\u4e3a\u5f53\u524d\u65e5\u671f\u7684\u5f53\u5e74")
            else:
                await self._send_text(chat_id, "\u65e0\u6548\u9009\u62e9\uff0c\u8bf7\u56de\u590d 1\u30012\u30013 \u6216 4")

        elif step == "ask_daily_time":
            import re
            m = re.match(r"^(\d{1,2}):(\d{2})$", text.strip())
            if not m:
                await self._send_text(chat_id, "\u683c\u5f0f\u9519\u8bef\uff0c\u8bf7\u8f93\u5165 HH:MM\uff0c\u4f8b\u5982 09:00")
                return
            hour, minute = int(m.group(1)), int(m.group(2))
            session["data"]["cron_expression"] = f"{minute} {hour} * * *"
            await self._create_subscription(chat_id, session)

        elif step == "ask_cron_expr":
            session["data"]["cron_expression"] = text.strip()
            await self._create_subscription(chat_id, session)

        elif step == "ask_reminder_datetime":
            import re
            m = re.match(r"^(\d{1,2})-(\d{1,2})\s+(\d{1,2}):(\d{2})$", text.strip())
            if not m:
                await self._send_text(chat_id, "\u683c\u5f0f\u9519\u8bef\uff0c\u8bf7\u8f93\u5165 MM-DD HH:MM\uff0c\u4f8b\u5982 05-27 15:30")
                return
            month, day, hour, minute = int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4))
            session["data"]["cron_expression"] = f"{minute} {hour} {day} {month} *"
            session["data"]["reminder_once"] = True
            await self._create_subscription(chat_id, session)

        elif step == "ask_folo_view":
            view_map = {
                "1": "all", "2": "articles", "3": "social",
                "4": "pictures", "5": "videos", "6": "audios", "7": "notifications",
            }
            v = view_map.get(text.strip(), text.strip().lower())
            valid_views = ("all", "articles", "social", "pictures", "videos", "audios", "notifications")
            if v not in valid_views:
                await self._send_text(chat_id, "\u65e0\u6548\u7c7b\u578b\uff0c\u8bf7\u56de\u590d\uff1aall / articles / social / pictures / videos / audios / notifications")
                return
            session["data"]["folo_view"] = v
            session["step"] = "ask_folo_limit"
            view_defaults = {"articles": 5, "audios": 1}
            default_n = view_defaults.get(v, 20)
            await self._send_text(chat_id,
                "<b>\u521b\u5efa Folo \u8ba2\u9605</b>\n\n"
                "\u6bcf\u6b21\u63a8\u9001\u8981\u5305\u542b\u591a\u5c11\u6761\u5185\u5bb9\uff1f\n"
                f"{default_n} \u2014 {default_n} \u6761\uff08\u9ed8\u8ba4\uff09\n"
                "10 \u2014 10 \u6761\n"
                "20 \u2014 20 \u6761\n"
                "\u8df3\u8fc7 \u2014 \u4f7f\u7528\u9ed8\u8ba4\u503c\n\n"
                "\u56de\u590d\u6570\u5b57 1-50\uff0c\u6216\u56de\u590d \u8df3\u8fc7")

        elif step == "ask_folo_limit":
            raw = text.strip()
            if raw.lower() not in ("\u8df3\u8fc7", "skip", "\u9ed8\u8ba4"):
                try:
                    n = int(raw)
                except ValueError:
                    await self._send_text(chat_id, "\u65e0\u6548\u6570\u5b57\uff0c\u8bf7\u56de\u590d 1-50 \u4e4b\u95f4\u7684\u6574\u6570\uff0c\u6216\u56de\u590d \u8df3\u8fc7")
                    return
                if n < 1 or n > 50:
                    await self._send_text(chat_id, "\u8303\u56f4\u8d85\u51fa 1-50\uff0c\u8bf7\u91cd\u65b8\u8f93\u5165")
                    return
                session["data"]["folo_limit"] = n
            session["step"] = "ask_folo_token"
            await self._send_text(chat_id,
                "<b>\u521b\u5efa Folo \u8ba2\u9605</b>\n\n"
                "\u8bf7\u8f93\u5165 Folo Token\uff08\u767b\u5f55 app.folo.is \u540e\u4ece Cookie \u83b7\u53d6\uff09\uff1a\n"
                "\u82e5\u4f7f\u7528\u670d\u52a1\u5668\u9ed8\u8ba4 Token\uff0c\u56de\u590d \u8df3\u8fc7 \u6216 skip")

        elif step == "ask_folo_token":
            token = text.strip()
            if token.lower() not in ("\u8df3\u8fc7", "skip", "\u9ed8\u8ba4"):
                session["data"]["folo_token"] = token
            await self._ask_schedule(chat_id, session)

        elif step == "ask_lingowhale_limit":
            raw = text.strip()
            try:
                n = int(raw) if raw else 1
            except ValueError:
                await self._send_text(chat_id, "\u65e0\u6548\u6570\u5b57\uff0c\u8bf7\u56de\u590d 0-30 \u4e4b\u95f4\u7684\u6574\u6570\uff08\u6216 1\uff09")
                return
            if n < 0 or n > 30:
                await self._send_text(chat_id, "\u8303\u56f4\u8d85\u51fa 0-30\uff0c\u8bf7\u91cd\u65b0\u8f93\u5165")
                return
            session["data"]["lingowhale_limit"] = n
            await self._ask_schedule(chat_id, session)

        elif step == "ask_rss_feed":
            raw = text.strip()
            if not raw:
                await self._send_text(chat_id, "地址不能为空，请重新输入 Feed 地址")
                return
            if raw.startswith(("http://", "https://")):
                session["data"]["rss_feed_url"] = raw
            else:
                session["data"]["rsshub_route"] = raw.lstrip("/")
            session["step"] = "ask_rss_limit"
            await self._send_text(chat_id,
                "<b>创建 RSS 订阅</b>\n\n"
                "每轮最多推送多少条新内容？\n"
                "10 — 10 条（默认）\n"
                "5 — 5 条\n"
                "20 — 20 条\n"
                "跳过 — 使用默认值\n\n"
                "回复数字 1-50，或回复 跳过")

        elif step == "ask_rss_limit":
            raw = text.strip()
            if raw.lower() not in ("跳过", "skip", "默认"):
                try:
                    n = int(raw)
                except ValueError:
                    await self._send_text(chat_id, "无效数字，请回复 1-50 之间的整数，或回复 跳过")
                    return
                if n < 1 or n > 50:
                    await self._send_text(chat_id, "范围超出 1-50，请重新输入")
                    return
                session["data"]["rss_limit"] = n
            await self._ask_schedule(chat_id, session)

        elif step == "ask_schedule":
            choice = text.strip()
            if choice == "1":
                session["data"]["cron_expression"] = None
                await self._create_subscription(chat_id, session)
            elif choice == "2":
                session["step"] = "ask_daily_time"
                await self._send_text(chat_id,
                    "\u8bf7\u8f93\u5165\u6bcf\u5929\u51e0\u70b9\u89e6\u53d1\uff1f\n"
                    "\u683c\u5f0f\uff1aHH:MM\uff08\u4f8b\u5982 09:00\uff09")
            elif choice == "3":
                session["step"] = "ask_cron_expr"
                await self._send_text(chat_id,
                    "\u8bf7\u8f93\u5165 Cron \u8868\u8fbe\u5f0f\uff1a\n"
                    "\u4f8b\u5982\uff1a0 9 * * * \u2014 \u6bcf\u5929 9:00\n"
                    "\u4f8b\u5982\uff1a0 */2 * * * \u2014 \u6bcf 2 \u5c0f\u65f6\n"
                    "\u5728\u7ebf\u751f\u6210\u5de5\u5177\uff1ahttps://crontab.guru")
            else:
                await self._send_text(chat_id, "\u65e0\u6548\u9009\u62e9\uff0c\u8bf7\u56de\u590d 1\u30012 \u6216 3")

    async def _ask_schedule(self, chat_id: int, session: dict):
        """询问 news/folo 订阅的定时方式（复用 reminder 的 daily/cron 步骤）"""
        session["step"] = "ask_schedule"
        await self._send_text(chat_id,
            "<b>\u521b\u5efa\u8ba2\u9605</b> \u2014 \u5b9a\u65f6\u8bbe\u7f6e\n\n"
            "\u8bf7\u9009\u62e9\u62d3\u53d6\u9891\u7387\uff1a\n"
            "1 \u2014 \u624b\u52a8\u89e6\u53d1\uff08\u9700\u8981\u65f6\u7528 /trigger\uff09\n"
            "2 \u2014 \u6bcf\u5929\u5b9a\u65f6\uff08\u6bcf\u5929\u56fa\u5b9a\u65f6\u95f4\u62d3\u53d6\uff09\n"
            "3 \u2014 \u81ea\u5b9a\u4e49 Cron\uff08\u7cbe\u786e\u63a7\u5236\u62d3\u53d6\u9891\u7387\uff09\n\n"
                    "\u56de\u590d 1\u30012 \u6216 3")

    async def _create_subscription(self, chat_id: int, session: dict):
        """根据已收集的参数调用API创建订阅"""
        sub_type = session["data"]["type"]
        if sub_type == "news":
            source = session["data"].get("news_source", "zhihu_hotlist")
            config = {"source": source}
            if source == "lingowhale_daily":
                config["lingowhale_limit"] = int(session["data"].get("lingowhale_limit", 1))
                config["include_detail"] = True
        elif sub_type == "lingowhale":
            config = {
                "source": "lingowhale_daily",
                "lingowhale_limit": int(session["data"].get("lingowhale_limit", 1)),
                "include_detail": True,
            }
            sub_type = "news"
        else:
            config = {}
        body = {
            "name": session["data"]["name"],
            "type": sub_type,
            "config": config,
            "notification_method": session["data"]["notification_method"],
            "ai_style": session["data"]["ai_style"],
        }
        if session["data"].get("cron_expression"):
            body["cron_expression"] = session["data"]["cron_expression"]
        if session["data"].get("reminder_message"):
            body["config"]["message"] = session["data"]["reminder_message"]
        if session["data"].get("reminder_once"):
            body["config"]["reminder_once"] = True
        if session["data"].get("folo_view"):
            body["config"]["folo_view"] = session["data"]["folo_view"]
        if session["data"].get("folo_token"):
            body["config"]["folo_token"] = session["data"]["folo_token"]
        if session["data"].get("folo_limit") is not None:
            body["config"]["folo_limit"] = session["data"]["folo_limit"]
        if session["data"].get("rss_feed_url"):
            body["config"]["feed_url"] = session["data"]["rss_feed_url"]
        if session["data"].get("rsshub_route"):
            body["config"]["rsshub_route"] = session["data"]["rsshub_route"]
        if session["data"].get("rss_limit") is not None:
            body["config"]["rss_limit"] = session["data"]["rss_limit"]
        del self._subscribe_sessions[chat_id]
        data = await self._call_api("POST", "/api/v1/subscriptions/", body)
        if "detail" in data:
            await self._send_text(chat_id, f"\u521b\u5efa\u5931\u8d25: {data['detail']}")
        else:
            sid = data["id"]
            lines = [
                f"\u2705 <b>\u8ba2\u9605\u5df2\u521b\u5efa</b>\n",
                f"\u540d\u79f0: {body['name']}",
                f"\u7c7b\u578b: {body['type']}",
                f"\u98ce\u683c: {body['ai_style']}",
                f"\u901a\u77e5: {body['notification_method']}",
            ]
            if session["data"].get("reminder_message"):
                lines.append(f"\u63d0\u9192: {session['data']['reminder_message']}")
            if session["data"].get("folo_view"):
                lines.append(f"\u5185\u5bb9\u7c7b\u578b: {session['data']['folo_view']}")
            if session["data"].get("rss_feed_url") or session["data"].get("rsshub_route"):
                lines.append("Feed: " + (session["data"].get("rss_feed_url") or session["data"].get("rsshub_route")))
            if session["data"].get("lingowhale_limit") is not None:
                lines.append(f"\u6bcf\u6b21\u671f\u6570: {session['data']['lingowhale_limit']}")
            if body.get("cron_expression"):
                lines.append(f"\u5b9a\u65f6: {body['cron_expression']}")
            lines.append(f"ID: <code>{sid}</code>\n")
            lines.append(f"/trigger {sid} \u89e6\u53d1\u6d4b\u8bd5")
            lines.append(f"/list \u67e5\u770b\u5217\u8868")
            await self._send_text(chat_id, "\n".join(lines))
