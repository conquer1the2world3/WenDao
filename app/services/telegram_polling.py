import asyncio
import html
import json
import logging
from typing import Any, Dict, List, Optional

import aiohttp

from app.core.config import settings
from app.core.redis_client import redis_client, ttl_until_midnight
from app.core.url_security import is_local_url
from app.services.ai_service import AIService
from app.services.notification_service import NotificationService, _build_audio_message_text
from app.services.rag_service import rag_service
from app.services.content_fetcher import ContentFetcher, mark_folo_read, mark_folo_unread, fetch_rss_feed, resolve_rss_feed_url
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
        # {chat_id: {"sub_id": str, "field": str, "message_id": Optional[int]}} — 交互式修改配置的会话状态
        self._config_sessions: Dict[Any, Dict[str, Any]] = {}
        # {chat_id: {"mode": "rag"|"addrss"}} — 单轮引导输入状态
        self._input_sessions: Dict[Any, Dict[str, Any]] = {}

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

    def _is_authorized_chat(self, chat_id: Any) -> bool:
        allowed = {
            str(cid).strip()
            for cid in (settings.TELEGRAM_ALLOWED_CHAT_IDS or [])
            if str(cid).strip()
        }
        if self.chat_id and str(self.chat_id).strip():
            allowed.add(str(self.chat_id).strip())
        if not allowed:
            return True
        return str(chat_id).strip() in allowed

    async def _handle_update(self, update: Dict[str, Any]):
        msg = update.get("message")
        if msg:
            chat_id = msg.get("chat", {}).get("id", self.chat_id)
            if not self._is_authorized_chat(chat_id):
                logger.warning(f"拒绝未授权的 Telegram 消息: chat_id={chat_id}")
                return
            text = msg.get("text", "")
            if text.startswith("/"):
                self._config_sessions.pop(chat_id, None)
                if hasattr(self, "_input_sessions"):
                    self._input_sessions.pop(chat_id, None)
                await self._handle_command(chat_id, text)
                return
            # 非命令文字 → 检查是否有进行中的交互
            if chat_id in self._config_sessions:
                await self._handle_config_conversation(chat_id, text)
                return
            if hasattr(self, "_input_sessions") and chat_id in self._input_sessions:
                await self._handle_guided_input(chat_id, text)
                return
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
        if not self._is_authorized_chat(chat_id):
            logger.warning(f"拒绝未授权的 Telegram 回调: chat_id={chat_id}")
            return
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
            elif action == "cfgs":
                await self._handle_cfg_select_sub(cq_id, chat_id, message_id, *args)
            elif action == "cfgp":
                await self._handle_cfg_open_new(cq_id, chat_id, *args)
            elif action == "cfgf":
                await self._handle_cfg_select_field(cq_id, chat_id, message_id, *args)
            elif action == "cfgt":
                await self._handle_cfg_toggle(cq_id, chat_id, message_id, *args)
            elif action == "cfgv":
                await self._handle_cfg_set_preset(cq_id, chat_id, message_id, *args)
            elif action == "cfgx":
                await self._handle_cfg_close(cq_id, chat_id, message_id)
            elif action == "act":
                await self._handle_sub_action(cq_id, chat_id, message_id, *args)
            elif action == "listp":
                await self._handle_list_page(cq_id, chat_id, message_id, *args)
            elif action == "histp":
                await self._handle_history_page(cq_id, chat_id, message_id, *args)
            elif action == "nav":
                await self._handle_nav_action(cq_id, chat_id, message_id, *args)
            elif action == "subb":
                await self._handle_subscribe_button(cq_id, chat_id, message_id, *args)
            elif action == "pre":
                await self._handle_preset_create(cq_id, chat_id, message_id, *args)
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
            is_audio = view_category == "audio"
            context = {
                "data": {"items": items, "source": source_name, "folo_view_category": view_category},
                "subscription_name": source_name,
                "ai_style": ai_style,
                "type": "folo",
            }
            ai_result = await self.ai_service.generate_notification_content(context)
            ai_summary = ai_result.get("content", "") if ai_result.get("success") else ""
            tg_kwargs = {"is_folo": True}
            if is_audio:
                tg_kwargs["is_audio"] = True
            telegraph_url = await self.notification_service._create_telegraph_page(
                items, source_name, ai_summary, **tg_kwargs,
            )

            await redis_client.set_cache(page_cache_key, {
                "items": items,
                "ai_summary": ai_summary,
                "telegraph_url": telegraph_url,
                "cursor": new_next_cursor,
            }, ttl_until_midnight())

            # 同步 Folo 已读标记与撤销已读缓存，保持与首页一致
            entry_ids = [it.get("entry_id") for it in items if it.get("entry_id")]
            if entry_ids and sub_id and message_id:
                push_key = f"folo:push:{sub_id}:{message_id}"
                titles = [it.get("title", "") for it in items if it.get("entry_id")]
                await redis_client.set_cache(push_key, {
                    "entry_ids": entry_ids,
                    "titles": titles,
                    "view_category": view_category,
                }, ttl_until_midnight())
                asyncio.ensure_future(mark_folo_read(entry_ids))

        await redis_client.set_cache(state_key, {
            **state,
            "page_num": next_page_num,
            "next_cursor": new_next_cursor,
        }, ttl_until_midnight())

        source_name = state.get("name", "Folo \u65f6\u95f4\u7ebf")
        ai_style = state.get("ai_style", "normal")
        view_category = state.get("view_category") or SubscriptionService.FOLO_VIEW_CATEGORY.get(state.get("view", 0), "default")
        if view_category == "audio":
            text = _build_audio_message_text(source_name, ai_summary, telegraph_url)
        else:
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
            "/start":     self._cmd_menu,
            "/menu":      self._cmd_menu,
            "/help":      self._cmd_help,
            "/list":      self._cmd_list,
            "/status":    self._cmd_status,
            "/trigger":   self._cmd_trigger,
            "/delete":    self._cmd_delete,
            "/retry":     self._cmd_retry,
            "/history":   self._cmd_history,
            "/rag":       self._cmd_rag,
            "/health":    self._cmd_health,
            "/subscribe": self._cmd_subscribe,
            "/addrss":    self._cmd_add_rss,
            "/config":    self._cmd_config,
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
        proxy = None if is_local_url(url) else settings.PROXY_URL
        async with self._session.request(method, url, json=body, headers=headers, timeout=30, proxy=proxy) as resp:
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
                {"command": "menu",      "description": "主控面板（全按钮零复制ID）"},
                {"command": "list",      "description": "订阅总控台（点击直接管理）"},
                {"command": "trigger",   "description": "快捷触发  /trigger [名称/ID]"},
                {"command": "config",    "description": "修改配置  /config [名称/ID]"},
                {"command": "status",    "description": "订阅详情  /status [名称/ID]"},
                {"command": "retry",     "description": "重试异常  /retry [名称/ID]"},
                {"command": "delete",    "description": "删除订阅  /delete [名称/ID]"},
                {"command": "history",   "description": "最近推送记录（支持翻页）"},
                {"command": "rag",       "description": "历史语义问答  /rag [问题]"},
                {"command": "health",    "description": "服务状态与 Token 统计"},
                {"command": "subscribe", "description": "引导创建订阅（按钮点选）"},
                {"command": "addrss",    "description": "快捷加 RSS  /addrss [链接]"},
                {"command": "help",      "description": "所有命令说明"},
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

    STATUS_ICON = {
        "active": "🟢",
        "completed": "✅",
        "pending": "🟡",
        "processing": "⏳",
        "retrying": "🟠",
        "failed": "🔴",
        "paused": "⏸️",
        "cancelled": "⚪",
    }

    async def _cmd_help(self, chat_id: int, args: list):
        lines = [
            "<b>可用命令（所有订阅指令均支持无参点选或按名称/前缀匹配，无需复制 UUID）：</b>",
            "",
            "/menu — 🏠 主控面板（全按钮入口）",
            "/list — 📚 订阅总控台（分页 + 点击进入操作卡片）",
            "/trigger [名称/ID] — ⚡ 快捷触发订阅（无参弹出列表）",
            "/config [名称/ID] — ⚙️ 交互式修改配置（阈值/条数/去重/富化/Cron）",
            "/status [名称/ID] — 📋 订阅详情与操作卡片",
            "/retry [名称/ID] — 🔄 重试异常订阅（优先列出失败项）",
            "/delete [名称/ID] — 🗑️ 删除订阅（二次确认）",
            "/history — 📜 最近推送记录（含 Telegraph 链接与翻页）",
            "/rag [问题] — 🔍 历史语义问答（无参进入引导提问）",
            "/health — 🩺 服务状态与 Token 消耗统计",
            "/subscribe — ➕ 交互式创建订阅（全程按钮点选）",
            "/addrss [链接] [名称] [条数] — 📰 快捷添加 RSS 订阅",
            "/help — 此帮助",
        ]
        await self._send_with_keyboard(
            chat_id,
            "\n".join(lines),
            {"inline_keyboard": [[{"text": "🏠 打开主控面板", "callback_data": "nav:menu"}]]},
        )

    def _render_main_menu(self) -> tuple[str, dict]:
        text = (
            "🏠 <b>AI 订阅助手 · 主控面板</b>\n\n"
            "点击下方按钮即可完成所有常用操作，无需手动复制订阅 ID："
        )
        markup = {
            "inline_keyboard": [
                [
                    {"text": "📚 我的订阅", "callback_data": "nav:list"},
                    {"text": "⚡ 快捷触发", "callback_data": "nav:trigger"},
                ],
                [
                    {"text": "⚙️ 修改配置", "callback_data": "nav:config"},
                    {"text": "🔄 重试异常", "callback_data": "nav:retry"},
                ],
                [
                    {"text": "📜 推送历史", "callback_data": "nav:history"},
                    {"text": "🔍 RAG 问答", "callback_data": "nav:rag"},
                ],
                [
                    {"text": "➕ 新建订阅", "callback_data": "nav:subscribe"},
                    {"text": "📰 快捷加RSS", "callback_data": "nav:addrss"},
                ],
                [
                    {"text": "✨ 精选预设", "callback_data": "nav:presets"},
                    {"text": "🩺 服务状态", "callback_data": "nav:health"},
                ],
            ]
        }
        return text, markup

    async def _cmd_menu(self, chat_id: int, args: list):
        text, markup = self._render_main_menu()
        await self._send_with_keyboard(chat_id, text, markup)

    TYPE_DISPLAY = {
        "zhihu": "知乎热榜",
        "lingowhale": "语鲸日报",
        "folo": "folo",
        "rss": "RSS",
        "weather": "天气",
        "stock": "股票",
        "reminder": "提醒",
        "custom": "自定义",
    }

    CATEGORY_ICON = {
        "news": "📰",
        "article": "📄",
        "podcast": "🎧",
        "media": "🎬",
        "weather": "🌤️",
        "stock": "📈",
        "reminder": "⏰",
        "custom": "🛠️",
    }

    @classmethod
    def _format_track_label(cls, sub: Dict[str, Any]) -> str:
        """返回 v2 分类与采集器展示标签。"""
        cat = str(sub.get("category") or "")
        icon = cls.CATEGORY_ICON.get(cat, "•")
        if sub.get("_v2_kind") == "rule":
            return f"{icon} 规则·{cat}"
        provider = str(sub.get("provider") or sub.get("type") or "")
        base = cls.TYPE_DISPLAY.get(provider, provider)
        return f"{icon} {base}" if cat else base

    @staticmethod
    def _adapt_source_for_bot(src: Dict[str, Any]) -> Dict[str, Any]:
        """Adapt v2 Source payload to the unified Bot display dict."""
        if not src or "id" not in src:
            return src
        enabled = bool(src.get("enabled", True))
        last_status = src.get("last_status")
        if not enabled:
            status = "paused"
        elif last_status == "error":
            status = "failed"
        else:
            status = "active"
        return {
            **src,
            "_v2_kind": "source",
            "type": src.get("provider", "custom"),
            "status": status,
            "cron_expression": src.get("fetch_cron"),
            "config": dict(src.get("fetch_config") or {}),
            "ai_style": src.get("category", "news"),
            "notification_method": "pool",
        }

    @staticmethod
    def _adapt_rule_for_bot(rule: Dict[str, Any]) -> Dict[str, Any]:
        """Adapt v2 DigestRule payload to the unified Bot config/display dict."""
        if not rule or "id" not in rule:
            return rule
        enabled = bool(rule.get("enabled", True))
        return {
            **rule,
            "_v2_kind": "rule",
            "type": f"rule:{rule.get('category', 'news')}",
            "status": "active" if enabled else "paused",
            "config": {
                "score_threshold": rule.get("score_threshold"),
                "max_items": rule.get("max_items"),
                "default_source_limit": rule.get("default_source_limit"),
                "topic_dedup": rule.get("topic_dedup"),
                "enable_enrichment": rule.get("enable_enrichment"),
                "enrich_top_n": rule.get("enrich_top_n"),
                "scoring_rubric": rule.get("scoring_rubric"),
                "profile": rule.get("profile"),
                "enable_scoring": rule.get("enable_scoring"),
            },
        }

    async def _fetch_all_subscriptions(self) -> List[Dict[str, Any]]:
        data = await self._call_api("GET", "/api/v1/sources")
        return [self._adapt_source_for_bot(s) for s in (data.get("items") or [])]

    async def _fetch_all_rules(self) -> List[Dict[str, Any]]:
        data = await self._call_api("GET", "/api/v1/digests/rules")
        return [self._adapt_rule_for_bot(r) for r in (data.get("items") or [])]

    async def _fetch_entity_by_id(self, entity_id: str) -> Optional[Dict[str, Any]]:
        """Lookup a v2 DigestRule or Source by UUID."""
        rule = await self._call_api("GET", f"/api/v1/digests/rules/{entity_id}")
        if rule and "id" in rule and "category" in rule and "ai_style" in rule:
            return self._adapt_rule_for_bot(rule)
        src = await self._call_api("GET", f"/api/v1/sources/{entity_id}")
        if src and "id" in src and "provider" in src:
            return self._adapt_source_for_bot(src)
        return None

    async def _resolve_subscriptions(self, query: str) -> List[Dict[str, Any]]:
        """按完整 ID / ID 前缀 / 名称模糊匹配 v2 信息源或推送规则。"""
        token = (query or "").strip()
        if not token:
            return []
        direct = await self._fetch_entity_by_id(token)
        if direct:
            return [direct]

        all_items = (await self._fetch_all_rules()) + (await self._fetch_all_subscriptions())
        # 1. ID 前缀匹配
        prefix_matches = [s for s in all_items if str(s.get("id", "")).startswith(token)]
        if prefix_matches:
            return prefix_matches
        # 2. 名称子串匹配（不区分大小写）
        ql = token.lower()
        return [s for s in all_items if ql in str(s.get("name", "")).lower()]

    async def _send_picker_for_op(
        self,
        chat_id: int,
        op: str,
        title: str,
        items: Optional[List[Dict[str, Any]]] = None,
        *,
        edit_message_id: Optional[int] = None,
        extra_row: Optional[List[dict]] = None,
    ) -> None:
        subs = items if items is not None else await self._fetch_all_subscriptions()
        if not subs:
            msg = "暂无订阅，先使用 /subscribe 或 /addrss 创建订阅。"
            if edit_message_id:
                await self._edit_message(chat_id, edit_message_id, msg)
            else:
                await self._send_text(chat_id, msg)
            return

        rows: List[List[dict]] = []
        for s in subs[:25]:
            sid = s.get("id", "")
            sname = str(s.get("name", "未命名"))[:20]
            stype = self._format_track_label(s)
            icon = self.STATUS_ICON.get(s.get("status", ""), "•")
            cb = f"cfgs:{sid}" if op == "cfg" else f"act:{op}:{sid}"
            rows.append([{"text": f"{icon} {sname} [{stype}]", "callback_data": cb}])
        if extra_row:
            rows.append(extra_row)
        rows.append([
            {"text": "🏠 主菜单", "callback_data": "nav:menu"},
            {"text": "❌ 关闭", "callback_data": "cfgx:"},
        ])
        markup = {"inline_keyboard": rows}
        if edit_message_id:
            await self._edit_with_keyboard(chat_id, edit_message_id, title, markup)
        else:
            await self._send_with_keyboard(chat_id, title, markup)

    def _render_list_page(
        self,
        items: List[Dict[str, Any]],
        total: int,
        page: int = 1,
        page_size: int = 8,
    ) -> tuple[str, dict]:
        total_pages = max(1, (len(items) + page_size - 1) // page_size)
        page = max(1, min(page, total_pages))
        start = (page - 1) * page_size
        page_items = items[start : start + page_size]

        lines = [f"📚 <b>订阅列表</b>（共 {total} 条，第 {page}/{total_pages} 页）\n"]
        rows: List[List[dict]] = []
        for s in page_items:
            sid = s["id"]
            name = html.escape(str(s.get("name", "未命名")), quote=False)
            sub_type = self._format_track_label(s)
            style = s.get("ai_style", "normal")
            status = s.get("status", "unknown")
            icon = self.STATUS_ICON.get(status, "•")
            cfg = s.get("config") or {}
            extras = []
            if cfg.get("score_threshold") is not None:
                extras.append(f"≥{cfg['score_threshold']}")
            if s.get("cron_expression"):
                extras.append(f"⏰{s['cron_expression']}")
            extra_str = f" | {' '.join(extras)}" if extras else ""
            lines.append(f"{icon} <b>{name}</b> ({sub_type} | {style}{extra_str})")
            rows.append([
                {"text": f"{icon} {str(s.get('name', '未命名'))[:22]} [{sub_type}]", "callback_data": f"act:st:{sid}"},
            ])

        lines.append("\n点击下方订阅进入操作卡片 👇")
        nav_row: List[dict] = []
        if page > 1:
            nav_row.append({"text": "⬅️ 上一页", "callback_data": f"listp:{page - 1}"})
        nav_row.append({"text": "🔄 刷新", "callback_data": f"listp:{page}"})
        if page < total_pages:
            nav_row.append({"text": "下一页 ➡️", "callback_data": f"listp:{page + 1}"})
        rows.append(nav_row)
        rows.append([
            {"text": "⚡ 快捷触发", "callback_data": "nav:trigger"},
            {"text": "➕ 新建订阅", "callback_data": "nav:subscribe"},
            {"text": "🏠 主菜单", "callback_data": "nav:menu"},
        ])
        return "\n".join(lines), {"inline_keyboard": rows}

    async def _cmd_list(self, chat_id: int, args: list):
        items = await self._fetch_all_subscriptions()
        if not items:
            await self._send_text(chat_id, "\u6682\u65e0\u4fe1\u606f\u6e90\u3002")
            return
        text, markup = self._render_list_page(items, len(items), page=1)
        await self._send_with_keyboard(chat_id, text, markup)

    async def _render_sub_card(self, data: Dict[str, Any], banner: str = "") -> tuple[str, dict]:
        sid = data["id"]
        raw_type = data.get("type", "?")
        type_display = self._format_track_label(data)
        cron_display = data.get("cron_expression") or "无"
        status = data.get("status", "?")
        icon = self.STATUS_ICON.get(status, "•")
        name = html.escape(str(data.get("name", "")), quote=False)
        config = data.get("config") or {}

        lines: List[str] = []
        if banner:
            lines.append(f"{banner}\n")
        lines.extend([
            f"{icon} <b>{name}</b>",
            f"状态: <code>{html.escape(str(status), quote=False)}</code> | 类型: <code>{html.escape(str(type_display), quote=False)}</code>",
            f"风格: <code>{html.escape(str(data.get('ai_style', 'normal')), quote=False)}</code> | 通知: <code>{html.escape(str(data.get('notification_method', 'telegram')), quote=False)}</code>",
            f"定时 Cron: <code>{html.escape(str(cron_display), quote=False)}</code>",
            f"重试: {data.get('retry_count', 0)}/{data.get('max_retries', 3)} | 创建: {str(data.get('created_at', ''))[:10]}",
        ])

        highlights = []
        if config.get("score_threshold") is not None:
            highlights.append(f"评分≥{config['score_threshold']}")
        if config.get("max_items"):
            highlights.append(f"上限{config['max_items']}条")
        if config.get("topic_dedup"):
            highlights.append("主题去重")
        if config.get("enable_enrichment"):
            highlights.append("深度富化")
        if config.get("extract_full_text"):
            highlights.append("全文抽取")
        if highlights:
            lines.append(f"策略: {' · '.join(highlights)}")

        if raw_type == "folo":
            folo_limit = config.get("folo_limit")
            folo_view_raw = config.get("folo_view")
            view_names = {-1: "全部", 0: "文章", 1: "社交", 2: "图片", 3: "视频", 4: "音频", 5: "通知"}
            if folo_view_raw is not None:
                try:
                    view_int = int(folo_view_raw)
                except (ValueError, TypeError):
                    view_int = None
                view_name = view_names.get(view_int, folo_view_raw) if view_int is not None else folo_view_raw
                lines.append(f"View: {view_name}")
            if folo_limit is not None:
                lines.append(f"Limit: {folo_limit}")
        elif raw_type == "lingowhale" or config.get("source") == "lingowhale_daily":
            lw_limit = config.get("lingowhale_limit")
            if lw_limit is not None:
                lines.append(f"期数: {lw_limit}")

        if status in ("failed", "retrying", "cancelled") and data.get("last_error"):
            lines.append(f"❗ 错误: <code>{html.escape(str(data['last_error'])[:180], quote=False)}</code>")

        lines.append(f"ID: <code>{sid[:8]}…</code>")

        is_paused = status == "paused"
        toggle_label = "▶️ 恢复" if is_paused else "⏸️ 暂停"
        markup = {
            "inline_keyboard": [
                [
                    {"text": "⚡ 立即触发", "callback_data": f"act:tr:{sid}"},
                    {"text": "⚙️ 修改配置", "callback_data": f"cfgs:{sid}"},
                    {"text": "🔄 重试", "callback_data": f"act:rt:{sid}"},
                ],
                [
                    {"text": toggle_label, "callback_data": f"act:tog:{sid}"},
                    {"text": "📜 推送历史", "callback_data": f"act:hist:{sid}"},
                    {"text": "🗑️ 删除", "callback_data": f"act:del:{sid}"},
                ],
                [
                    {"text": "⬅️ 返回列表", "callback_data": "listp:1"},
                    {"text": "🏠 主菜单", "callback_data": "nav:menu"},
                ],
            ]
        }
        return "\n".join(lines), markup

    async def _cmd_status(self, chat_id: int, args: list):
        if not args:
            await self._send_picker_for_op(chat_id, "st", "📋 <b>查看订阅详情</b>\n\n请选择订阅：")
            return
        query = " ".join(args).strip()
        matches = await self._resolve_subscriptions(query)
        if not matches:
            await self._send_text(chat_id, f"❌ 未找到匹配订阅: <code>{html.escape(query, quote=False)}</code>\n发送 /status 从按钮列表选择。")
            return
        if len(matches) > 1:
            await self._send_picker_for_op(chat_id, "st", f"找到 {len(matches)} 个匹配订阅，请选择：", matches)
            return
        text, markup = await self._render_sub_card(matches[0])
        await self._send_with_keyboard(chat_id, text, markup)

    async def _cmd_trigger(self, chat_id: int, args: list):
        if not args:
            await self._send_picker_for_op(
                chat_id,
                "tr",
                "⚡ <b>快捷触发订阅</b>\n\n点击任意订阅立即开始抓取与推送：",
                extra_row=[{"text": "⚡ 一键触发全部活跃订阅", "callback_data": "act:trall:"}],
            )
            return
        query = " ".join(args).strip()
        matches = await self._resolve_subscriptions(query)
        if not matches:
            await self._send_text(chat_id, f"❌ 未找到匹配订阅: <code>{html.escape(query, quote=False)}</code>\n发送 /trigger 直接点选。")
            return
        if len(matches) > 1:
            await self._send_picker_for_op(chat_id, "tr", f"找到 {len(matches)} 个匹配订阅，点击触发：", matches)
            return
        sub = matches[0]
        if sub.get("_v2_kind") == "rule":
            data = await self._call_api("POST", f"/api/v1/digests/rules/{sub['id']}/trigger", {"fetch_first": True})
            msg = f"推送完成（入选 {len(data.get('item_ids') or [])} 条）" if "id" in data else data.get("detail", "触发失败")
        else:
            data = await self._call_api("POST", f"/api/v1/sources/{sub['id']}/fetch")
            msg = f"抓取完成（抓回 {data.get('fetched', 0)} / 新增 {data.get('inserted', 0)}）" if "fetched" in data else data.get("detail", "抓取失败")
        await self._send_text(chat_id, f"⚡ <b>{html.escape(str(sub.get('name', '')), quote=False)}</b>：{html.escape(str(msg), quote=False)}")

    async def _send_delete_confirm(
        self,
        chat_id: int,
        sub: Dict[str, Any],
        *,
        edit_message_id: Optional[int] = None,
    ) -> None:
        sub_id = sub["id"]
        name = html.escape(str(sub.get("name", sub_id)), quote=False)
        markup = {"inline_keyboard": [[
            {"text": "✅ 确认删除", "callback_data": f"delete_confirm:yes:{sub_id}"},
            {"text": "❌ 取消", "callback_data": f"delete_confirm:no:{sub_id}"},
        ]]}
        text = f"⚠️ 确定要删除订阅 <b>{name}</b> 吗？"
        if edit_message_id:
            await self._edit_with_keyboard(chat_id, edit_message_id, text, markup)
        else:
            await self._send_with_keyboard(chat_id, text, markup)

    async def _cmd_delete(self, chat_id: int, args: list):
        if not args:
            await self._send_picker_for_op(chat_id, "del", "🗑️ <b>删除订阅</b>\n\n请选择要删除的订阅（将弹出二次确认）：")
            return
        query = " ".join(args).strip()
        matches = await self._resolve_subscriptions(query)
        if not matches:
            await self._send_text(chat_id, f"❌ 未找到匹配订阅: <code>{html.escape(query, quote=False)}</code>\n发送 /delete 直接点选。")
            return
        if len(matches) > 1:
            await self._send_picker_for_op(chat_id, "del", f"找到 {len(matches)} 个匹配订阅，请选择删除项：", matches)
            return
        await self._send_delete_confirm(chat_id, matches[0])

    async def _handle_delete_confirm(self, cq_id: str, chat_id: str, message_id: int, action: str = "", sub_id: str = ""):
        if action == "yes":
            entity = await self._fetch_entity_by_id(sub_id)
            if entity and entity.get("_v2_kind") == "rule":
                data = await self._call_api("DELETE", f"/api/v1/digests/rules/{sub_id}")
            else:
                data = await self._call_api("DELETE", f"/api/v1/sources/{sub_id}?delete_items=false")
            if "detail" in data:
                await self._edit_message(chat_id, message_id, f"\u5220\u9664\u5931\u8d25: {data['detail']}")
            else:
                await self._edit_message(chat_id, message_id, "\u2705 \u5df2\u5220\u9664")
        else:
            await self._edit_message(chat_id, message_id, "\u5df2\u53d6\u6d88\u5220\u9664")
        await self._answer_callback(cq_id)

    async def _cmd_retry(self, chat_id: int, args: list):
        if not args:
            all_subs = await self._fetch_all_subscriptions()
            failed = [s for s in all_subs if s.get("status") in ("failed", "retrying", "cancelled")]
            if failed:
                await self._send_picker_for_op(
                    chat_id,
                    "rt",
                    f"🔄 <b>重试异常订阅</b>（发现 {len(failed)} 个异常项）：",
                    failed,
                    extra_row=[{"text": f"🔄 一键重试全部 {len(failed)} 个失败项", "callback_data": "act:rtall:"}],
                )
            else:
                await self._send_picker_for_op(
                    chat_id,
                    "rt",
                    "✅ 当前无失败订阅。如需手动重试，可点选任意订阅：",
                    all_subs,
                )
            return
        query = " ".join(args).strip()
        matches = await self._resolve_subscriptions(query)
        if not matches:
            await self._send_text(chat_id, f"❌ 未找到匹配订阅: <code>{html.escape(query, quote=False)}</code>\n发送 /retry 直接点选。")
            return
        if len(matches) > 1:
            await self._send_picker_for_op(chat_id, "rt", f"找到 {len(matches)} 个匹配订阅，点击重试：", matches)
            return
        sub = matches[0]
        if sub.get("_v2_kind") == "rule":
            data = await self._call_api("POST", f"/api/v1/digests/rules/{sub['id']}/trigger", {"fetch_first": True})
            msg = f"重跑完成（入选 {len(data.get('item_ids') or [])} 条）" if "id" in data else data.get("detail", "重试失败")
        else:
            data = await self._call_api("POST", f"/api/v1/sources/{sub['id']}/fetch")
            msg = f"重抓完成（抓回 {data.get('fetched', 0)} / 新增 {data.get('inserted', 0)}）" if "fetched" in data else data.get("detail", "重试失败")
        await self._send_text(chat_id, f"🔄 <b>{html.escape(str(sub.get('name', '')), quote=False)}</b>：{html.escape(str(msg), quote=False)}")

    async def _render_history_page(
        self,
        page: int = 1,
        subscription_id: str = "",
        page_size: int = 6,
    ) -> tuple[str, dict]:
        page = max(1, int(page))
        path = f"/api/v1/digests/runs?page={page}&page_size={page_size}"
        if subscription_id:
            ent = await self._fetch_entity_by_id(subscription_id)
            if ent and ent.get("category"):
                path += f"&category={ent['category']}"
        data = await self._call_api("GET", path)
        items = data.get("items", [])
        total = int(data.get("total", len(items)))
        total_pages = max(1, (total + page_size - 1) // page_size)

        if not items:
            empty_text = "📭 暂无推送记录。"
            back_cb = f"act:st:{subscription_id}" if subscription_id else "nav:menu"
            return empty_text, {"inline_keyboard": [[{"text": "⬅️ 返回", "callback_data": back_cb}]]}

        header = f"📜 <b>最近推送记录</b>（共 {total} 条，第 {page}/{total_pages} 页）\n"
        lines = [header]
        for h in items:
            source = html.escape(str(h.get("category") or "?"), quote=False)
            date = html.escape(str(h.get("created_at", ""))[:16].replace("T", " "), quote=False)
            cnt = len(h.get("item_ids") or [])
            ai_preview = html.escape(str(h.get("ai_summary") or "").replace("\n", " ")[:75], quote=False)
            tg_url = str(h.get("telegraph_url") or "").strip()
            link_part = f' · <a href="{html.escape(tg_url, quote=True)}">查看详情</a>' if tg_url else ""
            lines.append(f"• [{date}] <b>{source}</b> ({cnt}条){link_part}")
            if ai_preview:
                lines.append(f"  {ai_preview}…")

        rows: List[List[dict]] = []
        nav_row: List[dict] = []
        if page > 1:
            nav_row.append({"text": "⬅️ 上一页", "callback_data": f"histp:{page - 1}:{subscription_id}"})
        nav_row.append({"text": "🔄 刷新", "callback_data": f"histp:{page}:{subscription_id}"})
        if page < total_pages:
            nav_row.append({"text": "下一页 ➡️", "callback_data": f"histp:{page + 1}:{subscription_id}"})
        rows.append(nav_row)

        footer_row: List[dict] = []
        if subscription_id:
            footer_row.append({"text": "⬅️ 返回订阅卡片", "callback_data": f"act:st:{subscription_id}"})
        footer_row.append({"text": "🔍 RAG 提问", "callback_data": "nav:rag"})
        footer_row.append({"text": "🏠 主菜单", "callback_data": "nav:menu"})
        rows.append(footer_row)

        return "\n".join(lines), {"inline_keyboard": rows}

    async def _cmd_history(self, chat_id: int, args: list):
        sub_id = ""
        if args:
            matches = await self._resolve_subscriptions(" ".join(args))
            if len(matches) == 1:
                sub_id = matches[0]["id"]
        text, markup = await self._render_history_page(page=1, subscription_id=sub_id)
        await self._send_with_keyboard(chat_id, text, markup)

    async def _run_rag_query(self, chat_id: int, question: str):
        try:
            msg_id = await self._send_text_with_return(chat_id, "🔍 正在搜索历史记录...")
        except Exception as e:
            logger.warning(f"RAG进度消息发送失败: {e}")
            msg_id = None
        try:
            data = await self._call_api("POST", "/api/v1/rag/query", {"query": question, "days": 30, "top_k": 8})
            answer = html.escape(str(data.get("answer", "查询失败")), quote=False)
            sources = data.get("sources", [])
            lines = ["<b>🔍 RAG 查询结果</b>\n", answer]
            if sources:
                source_names: List[str] = []
                for s in sources:
                    for sn in (s.get("source_names") or []):
                        if sn:
                            source_names.append(str(sn))
                    if not s.get("source_names") and s.get("title"):
                        source_names.append(str(s["title"])[:24])
                if source_names:
                    lines.append(f"\n来源: {html.escape(', '.join(dict.fromkeys(source_names))[:180], quote=False)}")
                lines.append(f"Token: {data.get('tokens_used', 0)}")
            text = "\n".join(lines)
            markup = {
                "inline_keyboard": [[
                    {"text": "🔍 继续追问", "callback_data": "nav:rag"},
                    {"text": "🏠 主菜单", "callback_data": "nav:menu"},
                ]]
            }
            if msg_id:
                await self._edit_with_keyboard(chat_id, msg_id, text, markup)
            else:
                await self._send_with_keyboard(chat_id, text, markup)
        except Exception as e:
            error_text = f"查询失败: {html.escape(str(e), quote=False)}"
            if msg_id:
                await self._edit_message(chat_id, msg_id, error_text)
            else:
                await self._send_text(chat_id, error_text)

    async def _cmd_rag(self, chat_id: int, args: list):
        if not args:
            if not hasattr(self, "_input_sessions"):
                self._input_sessions = {}
            self._input_sessions[chat_id] = {"mode": "rag"}
            await self._send_with_keyboard(
                chat_id,
                "🔍 <b>历史语义问答 (RAG)</b>\n\n请直接回复你想查询的问题（例如：<code>最近有什么 AI 大新闻</code>），回复 <code>取消</code> 退出：",
                {"inline_keyboard": [[{"text": "❌ 取消", "callback_data": "cfgx:"}]]},
            )
            return
        await self._run_rag_query(chat_id, " ".join(args))

    async def _render_health_panel(self) -> tuple[str, dict]:
        data = await self._call_api("GET", "/api/v1/health/")
        detailed = await self._call_api("GET", "/api/v1/health/detailed")
        item_stats = await self._call_api("GET", "/api/v1/items/stats")
        status = data.get("status", "unknown")
        redis_ok = data.get("redis_connected", False)
        pg_ok = data.get("postgres_connected", False)
        pgv_ok = data.get("pgvector_enabled", False)
        uptime = data.get("uptime", 0)
        hours = int(uptime // 3600)
        minutes = int((uptime % 3600) // 60)

        lines = [
            "🩺 <b>WenDao v2.0 服务状态</b>",
            f"状态: <code>{html.escape(str(status), quote=False)}</code> | PG: {'✅' if pg_ok else '❌'} | pgvector: {'✅' if pgv_ok else '❌'} | Redis: {'✅' if redis_ok else '❌'}",
            f"内容池: 活跃源 {item_stats.get('active_sources', 0)} · 未读 {item_stats.get('unread_total', 0)} · 已读 {item_stats.get('read_total', 0)}",
            f"运行时间: {hours}h{minutes}m",
        ]
        ai_usage = detailed.get("ai_usage") if isinstance(detailed, dict) else None
        if isinstance(ai_usage, dict):
            lines.append("")
            lines.append("<b>🤖 LLM 累计统计：</b>")
            lines.append(
                f"• 调用: {ai_usage.get('total_calls', 0)} 次 (失败 {ai_usage.get('total_errors', 0)})"
            )
            lines.append(f"• Tokens: {ai_usage.get('total_tokens', 0):,}")
            by_tm = ai_usage.get("by_tier_model") or {}
            for key, stat in list(by_tm.items())[:4]:
                lines.append(
                    f"  - <code>{html.escape(str(key), quote=False)}</code>: {stat.get('calls', 0)}次 / {stat.get('total_tokens', 0):,} tok"
                )

        markup = {
            "inline_keyboard": [
                [
                    {"text": "🔄 刷新状态", "callback_data": "nav:health_refresh"},
                    {"text": "🔄 查看异常订阅", "callback_data": "nav:retry"},
                ],
                [
                    {"text": "📚 我的订阅", "callback_data": "nav:list"},
                    {"text": "🏠 主菜单", "callback_data": "nav:menu"},
                ],
            ]
        }
        return "\n".join(lines), markup

    async def _cmd_health(self, chat_id: int, args: list):
        text, markup = await self._render_health_panel()
        await self._send_with_keyboard(chat_id, text, markup)

    async def _cmd_add_rss(self, chat_id: int, args: list):
        """快捷创建 RSS 订阅：/addrss [Feed链接] [名称] [条数]（无参进入引导输入）"""
        if not args:
            if not hasattr(self, "_input_sessions"):
                self._input_sessions = {}
            self._input_sessions[chat_id] = {"mode": "addrss"}
            await self._send_with_keyboard(
                chat_id,
                "📰 <b>快捷添加 RSS 订阅</b>\n\n"
                "请直接回复 Feed 链接或 RSSHub 路由（回复 <code>取消</code> 退出）：\n"
                "用法：&lt;Feed链接&gt; [名称] [条数]\n"
                "• 完整 URL 或 RSSHub 路由（如 <code>v2ex/topics/latest V2EX 5</code>）\n"
                "• 名称可选（默认用 feed 标题），条数可选 1-50（默认 10）",
                {"inline_keyboard": [[{"text": "❌ 取消", "callback_data": "cfgx:"}]]},
            )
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
            "provider": "rss",
            "category": "news",
            "fetch_config": {"feed_url": feed_url, "rss_limit": limit},
            "enabled": True,
        }
        data = await self._call_api("POST", "/api/v1/sources", body)
        if "detail" in data:
            await self._send_text(chat_id, f"创建失败: {html.escape(str(data['detail'])[:150], quote=False)}")
            return
        sid = data.get("id", "")
        await self._call_api("POST", f"/api/v1/sources/{sid}/fetch")
        await self._send_with_keyboard(
            chat_id,
            "✅ <b>RSS订阅已创建并触发首次抓取</b>\n\n"
            f"名称: {html.escape(name[:100], quote=False)}\n"
            f"Feed: {html.escape(feed_url[:120], quote=False)}\n"
            f"每轮: {limit} 条\n"
            f"ID: <code>{sid[:8]}…</code>",
            {
                "inline_keyboard": [
                    [
                        {"text": "⚙️ 配评分/全文抽取", "callback_data": f"cfgs:{sid}"},
                        {"text": "⚡ 再次触发", "callback_data": f"act:tr:{sid}"},
                    ],
                    [{"text": "📚 订阅列表", "callback_data": "listp:1"}],
                ]
            },
        )

    async def _cmd_subscribe(self, chat_id: int, args: list):
        """启动交互式创建订阅（支持带名称一步跳过首步，全程内联按钮点选）"""
        if args:
            self._subscribe_sessions[chat_id] = {"step": "ask_name", "data": {}}
            await self._handle_subscribe_conversation(chat_id, " ".join(args))
            return
        self._subscribe_sessions[chat_id] = {"step": "ask_name", "data": {}}
        await self._send_with_keyboard(
            chat_id,
            "➕ <b>创建订阅</b>\n\n请输入订阅名称（回复 <code>取消</code> 退出），或点击下方从精选预设一键创建：",
            {
                "inline_keyboard": [
                    [{"text": "✨ 从预设一键创建", "callback_data": "nav:presets"}],
                    [{"text": "❌ 取消创建", "callback_data": "subb:cancel"}],
                ]
            },
        )

    async def _handle_subscribe_conversation(self, chat_id: int, text: str):
        session = self._subscribe_sessions.get(chat_id)
        if not session:
            return

        if text.strip().lower() in ("cancel", "取消", "退出"):
            self._subscribe_sessions.pop(chat_id, None)
            await self._send_text(chat_id, "已取消创建订阅。")
            return

        step = session["step"]

        if step == "ask_name":
            session["data"]["name"] = text.strip()
            session["step"] = "ask_type"
            await self._send_with_keyboard(
                chat_id,
                "➕ <b>创建订阅</b>\n\n请选择订阅类型（点按钮或回复名称/1-7）：\n"
                "news (新闻/知乎/语鲸) · folo · rss · reminder · weather · stock · custom",
                {
                    "inline_keyboard": [
                        [
                            {"text": "📰 新闻(知乎/语鲸)", "callback_data": "subb:news"},
                            {"text": "📡 Folo 时间线", "callback_data": "subb:folo"},
                        ],
                        [
                            {"text": "🔗 通用 RSS", "callback_data": "subb:rss"},
                            {"text": "⏰ 定时提醒", "callback_data": "subb:reminder"},
                        ],
                        [
                            {"text": "🌤️ 天气", "callback_data": "subb:weather"},
                            {"text": "📈 股票", "callback_data": "subb:stock"},
                            {"text": "🛠️ 自定义", "callback_data": "subb:custom"},
                        ],
                        [{"text": "❌ 取消创建", "callback_data": "subb:cancel"}],
                    ]
                },
            )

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
                await self._send_with_keyboard(
                    chat_id,
                    "➕ <b>创建订阅</b>\n\n请选择通知方式：",
                    {
                        "inline_keyboard": [
                            [
                                {"text": "📱 Telegram（推荐）", "callback_data": "subb:telegram"},
                                {"text": "🔗 Webhook", "callback_data": "subb:webhook"},
                            ],
                            [{"text": "❌ 取消创建", "callback_data": "subb:cancel"}],
                        ]
                    },
                )
            elif t == "news":
                session["step"] = "ask_news_source"
                await self._send_with_keyboard(
                    chat_id,
                    "📰 <b>选择新闻来源</b>\n\n1 — zhihu_hotlist (知乎热榜)\n2 — lingowhale_daily (语鲸日报)",
                    {
                        "inline_keyboard": [
                            [
                                {"text": "🔥 知乎热榜", "callback_data": "subb:1"},
                                {"text": "🐳 语鲸日报", "callback_data": "subb:2"},
                            ],
                            [{"text": "❌ 取消创建", "callback_data": "subb:cancel"}],
                        ]
                    },
                )
            else:
                session["step"] = "ask_style"
                await self._send_with_keyboard(
                    chat_id,
                    "🎨 <b>选择 AI 简报风格</b>\n\nnormal 标准 · concise 极简 · detailed 深度 · humorous 幽默",
                    {
                        "inline_keyboard": [
                            [
                                {"text": "normal 标准", "callback_data": "subb:normal"},
                                {"text": "concise 极简", "callback_data": "subb:concise"},
                            ],
                            [
                                {"text": "detailed 深度", "callback_data": "subb:detailed"},
                                {"text": "humorous 幽默", "callback_data": "subb:humorous"},
                            ],
                            [{"text": "❌ 取消创建", "callback_data": "subb:cancel"}],
                        ]
                    },
                )

        elif step == "ask_news_source":
            source_map = {"1": "zhihu_hotlist", "2": "lingowhale_daily"}
            s = source_map.get(text.strip())
            if not s:
                await self._send_text(chat_id, "\u65e0\u6548\u9009\u62e9\uff0c\u8bf7\u56de\u590d 1 \u6216 2")
                return
            session["data"]["news_source"] = s
            session["step"] = "ask_style"
            await self._send_with_keyboard(
                chat_id,
                "🎨 <b>选择 AI 简报风格</b>\n\nnormal 标准 · concise 极简 · detailed 深度 · humorous 幽默",
                {
                    "inline_keyboard": [
                        [
                            {"text": "normal 标准", "callback_data": "subb:normal"},
                            {"text": "concise 极简", "callback_data": "subb:concise"},
                        ],
                        [
                            {"text": "detailed 深度", "callback_data": "subb:detailed"},
                            {"text": "humorous 幽默", "callback_data": "subb:humorous"},
                        ],
                        [{"text": "❌ 取消创建", "callback_data": "subb:cancel"}],
                    ]
                },
            )

        elif step == "ask_style":
            style_map = {"1": "normal", "2": "concise", "3": "detailed", "4": "humorous"}
            s = style_map.get(text.strip(), text.strip().lower())
            if s not in ("normal", "concise", "detailed", "humorous"):
                await self._send_text(chat_id, "\u65e0\u6548\u98ce\u683c\uff0c\u8bf7\u56de\u590d\uff1anormal / concise / detailed / humorous")
                return
            session["data"]["ai_style"] = s
            session["step"] = "ask_notification"
            await self._send_with_keyboard(
                chat_id,
                "📬 <b>选择通知方式</b>",
                {
                    "inline_keyboard": [
                        [
                            {"text": "📱 Telegram（推荐）", "callback_data": "subb:telegram"},
                            {"text": "🔗 Webhook", "callback_data": "subb:webhook"},
                        ],
                        [{"text": "❌ 取消创建", "callback_data": "subb:cancel"}],
                    ]
                },
            )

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
                    "• 完整 URL，如 https://rsshub.app/v2ex/topics/latest\n"
                    "• RSSHub 路由路径，如 v2ex/topics/latest（自动拼接服务器 RSSHUB_BASE_URL）\n"
                    "• 任意 RSS/Atom 地址均可")
                return

            if session["data"].get("type") == "folo":
                session["step"] = "ask_folo_view"
                await self._send_with_keyboard(
                    chat_id,
                    "📡 <b>创建 Folo 订阅</b>\n\n请选择内容视图：",
                    {
                        "inline_keyboard": [
                            [
                                {"text": "📚 文章(articles)", "callback_data": "subb:articles"},
                                {"text": "💬 社交(social)", "callback_data": "subb:social"},
                            ],
                            [
                                {"text": "🎧 音频(audios)", "callback_data": "subb:audios"},
                                {"text": "🔔 通知(notifications)", "callback_data": "subb:notifications"},
                            ],
                            [
                                {"text": "🖼️ 图片", "callback_data": "subb:pictures"},
                                {"text": "🎬 视频", "callback_data": "subb:videos"},
                                {"text": "🌐 全部", "callback_data": "subb:all"},
                            ],
                            [{"text": "❌ 取消创建", "callback_data": "subb:cancel"}],
                        ]
                    },
                )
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
        """询问 news/folo 订阅的定时方式（按钮点选 + 手动回复兼容）"""
        session["step"] = "ask_schedule"
        await self._send_with_keyboard(
            chat_id,
            "⏰ <b>创建订阅 — 定时设置</b>\n\n请选择抓取频率：\n"
            "1 — 手动触发 · 2 — 每天定时 · 3 — 自定义 Cron",
            {
                "inline_keyboard": [
                    [
                        {"text": "🖐️ 仅手动触发", "callback_data": "subb:1"},
                        {"text": "⏰ 每天定时", "callback_data": "subb:2"},
                    ],
                    [
                        {"text": "🔧 自定义 Cron", "callback_data": "subb:3"},
                        {"text": "❌ 取消创建", "callback_data": "subb:cancel"},
                    ],
                ]
            },
        )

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
        raw_type = str(body.get("type") or "custom").lower()
        raw_cfg = dict(body.get("config") or {})
        if raw_type == "news" and raw_cfg.get("source") == "zhihu_hotlist":
            provider = "zhihu"
        elif raw_type == "lingowhale" or (raw_type == "news" and raw_cfg.get("source") == "lingowhale_daily"):
            provider = "lingowhale"
        elif raw_type in ("folo", "rss", "weather", "stock", "reminder"):
            provider = raw_type
        else:
            provider = "custom"
        source_payload: Dict[str, Any] = {
            "name": body["name"],
            "provider": provider,
            "fetch_config": raw_cfg,
            "fetch_cron": body.get("cron_expression"),
            "enabled": True,
        }
        data = await self._call_api("POST", "/api/v1/sources", source_payload)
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
            lines.append(f"ID: <code>{sid[:8]}…</code>")
            await self._send_with_keyboard(
                chat_id,
                "\n".join(lines),
                {
                    "inline_keyboard": [
                        [
                            {"text": "⚡ 立即触发测试", "callback_data": f"act:tr:{sid}"},
                            {"text": "⚙️ 配评分/去重", "callback_data": f"cfgs:{sid}"},
                        ],
                        [{"text": "📚 查看订阅列表", "callback_data": "listp:1"}],
                    ]
                },
            )

    # ------------------------------------------------------------------ #
    #  Interactive /config command & callbacks
    # ------------------------------------------------------------------ #

    _CFG_SHORT_TO_FIELD = {
        "st": "score_threshold",
        "mi": "max_items",
        "sl": "default_source_limit",
        "es": "enable_scoring",
        "td": "topic_dedup",
        "en": "enable_enrichment",
        "ft": "extract_full_text",
        "lwft": "lingowhale_fetch_full_text",
        "style": "ai_style",
        "cron": "cron_expression",
        "rl": "rss_limit",
        "fl": "folo_limit",
        "rb": "scoring_rubric",
        "kv": "custom_kv",
    }

    _RUBRIC_PRESETS = {
        "relaxed": (
            "宽松精选（推荐日常阅读）：\n"
            "8-10分：重要发布、深度分析或高价值工具；\n"
            "6-7.9分：有信息增量的新闻动态、实用经验、有趣讨论；\n"
            "4-5.9分：常规日常动态或次要补充；\n"
            "0-3.9分：纯水帖、软文广告、情绪引战、标题党。"
        ),
        "tech": (
            "硬核技术与AI：\n"
            "8-10分：大模型/开源框架首发、工程架构复盘、性能优化、论文解读；\n"
            "6-7.9分：实用开发工具、产品重要更新、有细节的技术评测；\n"
            "4-5.9分：泛泛而谈的行业观察或二手转载；\n"
            "0-3.9分：营销软文、无技术细节的公告或灌水贴。"
        ),
        "balanced": (
            "均衡综合（宽口径保量）：\n"
            "只要有明确事实信息或可读观点即给 6.5 分以上；\n"
            "深度干货/重磅事件给 8-10 分；\n"
            "仅对明显广告、标题党、重复搬运和无意义水帖给 5 分以下。"
        ),
    }

    async def _send_with_keyboard(self, chat_id: int, text: str, reply_markup: dict) -> Optional[int]:
        if getattr(self, "_session", None) is None:
            await self._send_text(chat_id, text)
            return None
        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        async with self._session.post(
            url,
            json={
                "chat_id": chat_id,
                "text": text,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
                "reply_markup": reply_markup,
            },
            timeout=15,
            proxy=settings.PROXY_URL,
        ) as resp:
            result = await resp.json()
            if result.get("ok"):
                return result["result"]["message_id"]
            return None

    async def _edit_with_keyboard(self, chat_id: int, message_id: int, text: str, reply_markup: dict) -> None:
        url = f"https://api.telegram.org/bot{self.bot_token}/editMessageText"
        async with self._session.post(
            url,
            json={
                "chat_id": chat_id,
                "message_id": message_id,
                "text": text,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
                "reply_markup": reply_markup,
            },
            timeout=15,
            proxy=settings.PROXY_URL,
        ) as resp:
            await resp.json()

    @staticmethod
    def _mask_sensitive_value(key: str, value: Any) -> str:
        kl = key.lower()
        if any(s in kl for s in ("token", "secret", "password", "cookie")):
            val_str = str(value or "")
            return f"{val_str[:4]}***" if len(val_str) > 4 else "***"
        text = str(value)
        return text[:60] + ("..." if len(text) > 60 else "")

    def _render_config_panel(self, sub: Dict[str, Any], banner: str = "") -> tuple[str, dict]:
        sub_id = sub.get("id", "")
        name = html.escape(str(sub.get("name", "未命名")), quote=False)
        is_rule = sub.get("_v2_kind") == "rule"
        cfg = sub.get("config") or {}
        cron = sub.get("cron_expression") or "未设置"

        lines: List[str] = []
        if banner:
            lines.append(f"{banner}\n")

        if is_rule:
            category = str(sub.get("category") or "news")
            ai_style = str(sub.get("ai_style", "normal"))
            notify = str(sub.get("notification_method", "telegram"))
            threshold = cfg.get("score_threshold")
            enable_scoring = bool(cfg.get("enable_scoring", False)) or (threshold is not None)
            max_items = cfg.get("max_items")
            default_source_limit = cfg.get("default_source_limit")
            topic_dedup = bool(cfg.get("topic_dedup", False))
            enable_enrichment = bool(cfg.get("enable_enrichment", False))
            enrich_top_n = cfg.get("enrich_top_n")
            rubric = cfg.get("scoring_rubric")
            profile = cfg.get("profile") or "默认"

            lines.extend([
                f"⚙️ <b>推送规则配置：{name}</b>",
                f"分类: <code>{html.escape(category, quote=False)}</code> | 风格: <code>{html.escape(ai_style, quote=False)}</code> | 通知: <code>{html.escape(notify, quote=False)}</code>",
                f"定时 Cron: <code>{html.escape(str(cron), quote=False)}</code> | Profile: <code>{html.escape(str(profile), quote=False)}</code>",
                "",
                "<b>智能筛选、去重与富化：</b>",
                f"• 评分阈值 (<code>score_threshold</code>): <code>{threshold if threshold is not None else '未开启'}</code>",
                f"• Pass-1 评分 (<code>enable_scoring</code>): <code>{'开启' if enable_scoring else '关闭'}</code>",
                f"• 最大条数 (<code>max_items</code>): <code>{max_items if max_items else '不限'}</code>",
                f"• 单源上限 (<code>default_source_limit</code>): <code>{default_source_limit if default_source_limit else '不限'}</code>",
                f"• 主题去重 (<code>topic_dedup</code>): <code>{'开启' if topic_dedup else '关闭'}</code>",
                f"• 块级富化 (<code>enable_enrichment</code>): <code>{'开启' if enable_enrichment else '关闭'}</code> (Top {enrich_top_n or 0})",
            ])
            if rubric:
                rubric_str = str(rubric).strip()
                preview = rubric_str[:600] + ("…" if len(rubric_str) > 600 else "")
                lines.append("\n<b>📝 当前自定义评分标准：</b>")
                lines.append(f"<blockquote>{html.escape(preview, quote=False)}</blockquote>")
            else:
                lines.append("• 评分标准 (<code>scoring_rubric</code>): <code>默认（内置 Profile 标准）</code>")

            lines.append("\n点击下方按钮即可修改 👇")
            rows: List[List[dict]] = [
                [
                    {"text": f"🎯 评分阈值 ({threshold if threshold is not None else '关'})", "callback_data": f"cfgf:{sub_id}:st"},
                    {"text": f"📊 最大条数 ({max_items or '不限'})", "callback_data": f"cfgf:{sub_id}:mi"},
                ],
                [
                    {"text": f"📊 单源上限 ({default_source_limit or '不限'})", "callback_data": f"cfgf:{sub_id}:sl"},
                    {"text": f"🧩 主题去重: {'开' if topic_dedup else '关'}", "callback_data": f"cfgt:{sub_id}:td"},
                ],
                [
                    {"text": f"🤖 Pass-1评分: {'开' if bool(cfg.get('enable_scoring')) else '关'}", "callback_data": f"cfgt:{sub_id}:es"},
                    {"text": f"✨ 深度富化: {'开' if enable_enrichment else '关'}", "callback_data": f"cfgt:{sub_id}:en"},
                ],
                [
                    {"text": f"🎨 AI 风格 ({ai_style})", "callback_data": f"cfgf:{sub_id}:style"},
                    {"text": "⏰ 定时 Cron", "callback_data": f"cfgf:{sub_id}:cron"},
                ],
                [
                    {"text": "📝 评分标准" + ("(已设)" if rubric else ""), "callback_data": f"cfgf:{sub_id}:rb"},
                ],
                [{"text": "✅ 完成", "callback_data": "cfgx:"}],
            ]
            return "\n".join(lines), {"inline_keyboard": rows}

        # Source panel: fetch parameters only (URL dedup is automatic in v2.0; scoring/enrichment live on DigestRule)
        provider = str(sub.get("provider") or sub.get("type") or "custom")
        category = str(sub.get("category") or "news")
        lines.extend([
            f"⚙️ <b>信息源抓取配置：{name}</b>",
            f"采集器: <code>{html.escape(provider, quote=False)}</code> | 分类: <code>{html.escape(category, quote=False)}</code>",
            f"抓取 Cron: <code>{html.escape(str(cron), quote=False)}</code>",
            "<i>注：URL 去重由 v2.0 自动强制执行；评分/主题去重/富化请在对应「推送规则」中配置。</i>",
        ])

        if cfg:
            lines.append("\n<b>当前抓取参数 (fetch_config)：</b>")
            for k, v in list(cfg.items())[:12]:
                lines.append(
                    f"• <code>{html.escape(str(k), quote=False)}</code>: <code>{html.escape(self._mask_sensitive_value(k, v), quote=False)}</code>"
                )
        else:
            lines.append("\n<i>当前无额外抓取参数。</i>")

        lines.append("\n点击下方按钮即可修改 👇")
        rows = [[{"text": "⏰ 抓取 Cron", "callback_data": f"cfgf:{sub_id}:cron"}]]
        if provider == "rss":
            extract_full_text = bool(cfg.get("extract_full_text", False))
            rows.append([
                {"text": f"📥 RSS条数 ({cfg.get('rss_limit') or settings.RSS_DEFAULT_LIMIT})", "callback_data": f"cfgf:{sub_id}:rl"},
                {"text": f"📰 全文抽取: {'开' if extract_full_text else '关'}", "callback_data": f"cfgt:{sub_id}:ft"},
            ])
        elif provider == "folo":
            rows.append([
                {"text": f"📥 Folo条数 ({cfg.get('folo_limit') or 10})", "callback_data": f"cfgf:{sub_id}:fl"},
            ])
        elif provider == "lingowhale":
            lw_ft = bool(cfg.get("lingowhale_fetch_full_text", False))
            rows.append([
                {"text": f"📰 语鲸抓全文: {'开' if lw_ft else '关'}", "callback_data": f"cfgt:{sub_id}:lwft"},
            ])

        rows.append([{"text": "🔧 高级键值(key=val)", "callback_data": f"cfgf:{sub_id}:kv"}])
        rows.append([{"text": "✅ 完成", "callback_data": "cfgx:"}])
        return "\n".join(lines), {"inline_keyboard": rows}

    async def _resolve_sub_by_id_or_prefix(self, token: str) -> Optional[Dict[str, Any]]:
        matches = await self._resolve_subscriptions(token)
        return matches[0] if len(matches) == 1 else None

    async def _cmd_config(self, chat_id: int, args: list):
        """交互式引导修改订阅配置：/config [id或前缀]"""
        if args and args[0].lower() in ("cancel", "取消"):
            self._config_sessions.pop(chat_id, None)
            await self._send_text(chat_id, "已取消配置修改。")
            return

        if args:
            sub = await self._resolve_sub_by_id_or_prefix(args[0].strip())
            if not sub:
                await self._send_text(chat_id, f"❌ 未找到匹配的订阅: <code>{html.escape(args[0], quote=False)}</code>\n发送 /config 从列表选择。")
                return
            text, markup = self._render_config_panel(sub)
            await self._send_with_keyboard(chat_id, text, markup)
            return

        rules = await self._fetch_all_rules()
        sources = await self._fetch_all_subscriptions()
        items = rules + sources
        if not items:
            await self._send_text(chat_id, "暂无推送规则或信息源，先使用 /subscribe 或 /addrss 创建。")
            return

        rows: List[List[dict]] = []
        for sub in items[:25]:
            sid = sub.get("id", "")
            sname = str(sub.get("name", "未命名"))[:22]
            badge = f"推送规则·{sub.get('category', '')}" if sub.get("_v2_kind") == "rule" else self._format_track_label(sub)
            rows.append([{"text": f"⚙️ {sname} [{badge}]", "callback_data": f"cfgs:{sid}"}])
        rows.append([{"text": "❌ 取消", "callback_data": "cfgx:"}])

        await self._send_with_keyboard(
            chat_id,
            "⚙️ <b>修改推送规则 / 信息源配置</b>\n\n评分标准、阈值、富化请在「推送规则」中修改：",
            {"inline_keyboard": rows},
        )

    async def _handle_cfg_select_sub(self, cq_id: str, chat_id: int, message_id: int, sub_id: str = ""):
        self._config_sessions.pop(chat_id, None)
        await self._answer_callback(cq_id)
        sub = await self._fetch_entity_by_id(sub_id)
        if not sub:
            await self._edit_message(chat_id, message_id, "❌ 规则或信息源不存在。")
            return
        text, markup = self._render_config_panel(sub)
        await self._edit_with_keyboard(chat_id, message_id, text, markup)

    async def _handle_cfg_open_new(self, cq_id: str, chat_id: int, sub_id: str = ""):
        """从推送消息底部点击「⚙️ 配置」时，发送独立配置面板消息（不覆盖原推送正文）。"""
        self._config_sessions.pop(chat_id, None)
        await self._answer_callback(cq_id)
        sub = await self._fetch_entity_by_id(sub_id)
        if not sub:
            await self._send_text(chat_id, "❌ 规则或信息源不存在。")
            return
        text, markup = self._render_config_panel(sub)
        await self._send_with_keyboard(chat_id, text, markup)

    async def _apply_config_update(
        self,
        sub_id: str,
        *,
        top_updates: Optional[Dict[str, Any]] = None,
        config_updates: Optional[Dict[str, Any]] = None,
        config_deletes: Optional[List[str]] = None,
    ) -> tuple[Optional[Dict[str, Any]], Optional[str]]:
        sub = await self._fetch_entity_by_id(sub_id)
        if not sub:
            return None, "规则或信息源不存在"

        if sub.get("_v2_kind") == "rule":
            rule_fields = {
                "cron_expression", "ai_style", "profile", "enable_scoring",
                "score_threshold", "max_items", "default_source_limit",
                "topic_dedup", "enable_enrichment", "enrich_top_n",
                "scoring_rubric", "enabled", "name",
            }
            body: Dict[str, Any] = {}
            for k, v in (top_updates or {}).items():
                if k == "status":
                    body["enabled"] = v != "paused"
                elif k in rule_fields:
                    body[k] = v
            for k in (config_deletes or []):
                if k in rule_fields:
                    body[k] = None
            for k, v in (config_updates or {}).items():
                if k in rule_fields:
                    body[k] = v
            updated = await self._call_api("PUT", f"/api/v1/digests/rules/{sub_id}", body)
            if not updated or "detail" in updated:
                return None, str((updated or {}).get("detail", "更新推送规则失败"))
            return self._adapt_rule_for_bot(updated), None

        body = {}
        for k, v in (top_updates or {}).items():
            if k == "cron_expression":
                body["fetch_cron"] = v
            elif k == "status":
                body["enabled"] = v != "paused"
            elif k == "name":
                body["name"] = v
        if config_updates or config_deletes:
            cfg = dict(sub.get("config") or {})
            for k in (config_deletes or []):
                cfg.pop(k, None)
            if config_updates:
                cfg.update(config_updates)
            body["fetch_config"] = cfg

        updated = await self._call_api("PUT", f"/api/v1/sources/{sub_id}", body)
        if not updated or "detail" in updated:
            return None, str((updated or {}).get("detail", "更新信息源失败"))
        return self._adapt_source_for_bot(updated), None

    async def _handle_cfg_toggle(self, cq_id: str, chat_id: int, message_id: int, sub_id: str = "", short_field: str = ""):
        field = self._CFG_SHORT_TO_FIELD.get(short_field)
        if not field:
            await self._answer_callback(cq_id, "未知开关")
            return
        sub = await self._fetch_entity_by_id(sub_id)
        if not sub:
            await self._answer_callback(cq_id, "规则或信息源不存在")
            return
        cfg = sub.get("config") or {}
        new_val = not bool(cfg.get(field, False))
        updated, err = await self._apply_config_update(sub_id, config_updates={field: new_val})
        if err:
            await self._answer_callback(cq_id, f"更新失败: {err[:40]}")
            return
        state_str = "已开启" if new_val else "已关闭"
        await self._answer_callback(cq_id, f"{field} {state_str}")
        text, markup = self._render_config_panel(updated, banner=f"✅ <code>{field}</code> {state_str}")
        await self._edit_with_keyboard(chat_id, message_id, text, markup)

    async def _handle_cfg_select_field(self, cq_id: str, chat_id: int, message_id: int, sub_id: str = "", short_field: str = ""):
        field = self._CFG_SHORT_TO_FIELD.get(short_field)
        if not field:
            await self._answer_callback(cq_id, "未知配置项")
            return
        await self._answer_callback(cq_id)

        if short_field == "st":
            self._config_sessions[chat_id] = {"sub_id": sub_id, "field": field, "message_id": message_id}
            markup = {
                "inline_keyboard": [
                    [
                        {"text": "5.0", "callback_data": f"cfgv:{sub_id}:st:5.0"},
                        {"text": "5.5", "callback_data": f"cfgv:{sub_id}:st:5.5"},
                        {"text": "6.0 (推荐)", "callback_data": f"cfgv:{sub_id}:st:6.0"},
                        {"text": "7.0", "callback_data": f"cfgv:{sub_id}:st:7.0"},
                    ],
                    [
                        {"text": "🚫 关闭评分过滤", "callback_data": f"cfgv:{sub_id}:st:off"},
                        {"text": "⬅️ 返回", "callback_data": f"cfgs:{sub_id}"},
                    ],
                ]
            }
            await self._edit_with_keyboard(
                chat_id, message_id,
                "🎯 <b>设置评分阈值 (score_threshold)</b>\n\n"
                "仅将 Pass-1 评分 ≥ 阈值的内容作为精选推送（未入选条目仍会附于全文页末，不会丢失）。\n"
                "建议从 <code>6.0</code> 开始（<code>7.0</code> 适合信息量极大的源严格精选）。\n"
                "点击下方预设，或直接回复任意 0-10 数字（回复 <code>关闭</code> 停用，<code>取消</code> 退出）：",
                markup,
            )
            return

        if short_field == "rb":
            self._config_sessions[chat_id] = {"sub_id": sub_id, "field": field, "message_id": message_id}
            sub = await self._fetch_entity_by_id(sub_id)
            cur_rubric = ((sub or {}).get("config") or {}).get("scoring_rubric")
            if cur_rubric:
                cur_block = (
                    "<b>当前已设置的自定义评分标准：</b>\n"
                    f"<blockquote>{html.escape(str(cur_rubric)[:1200], quote=False)}</blockquote>\n\n"
                )
            else:
                cur_block = "<b>当前状态：</b>未自定义（使用内置 Profile 默认标准）\n\n"
            markup = {
                "inline_keyboard": [
                    [
                        {"text": "🌿 宽松精选(推荐)", "callback_data": f"cfgv:{sub_id}:rb:relaxed"},
                        {"text": "💻 硬核技术AI", "callback_data": f"cfgv:{sub_id}:rb:tech"},
                    ],
                    [
                        {"text": "⚖️ 均衡保量", "callback_data": f"cfgv:{sub_id}:rb:balanced"},
                        {"text": "🔄 恢复默认", "callback_data": f"cfgv:{sub_id}:rb:off"},
                    ],
                    [{"text": "⬅️ 返回配置面板", "callback_data": f"cfgs:{sub_id}"}],
                ]
            }
            await self._edit_with_keyboard(
                chat_id,
                message_id,
                "📝 <b>自定义 Pass-1 评分标准 (scoring_rubric)</b>\n\n"
                f"{cur_block}"
                "可点击下方一键套用常用模板，或直接回复你的自定义标准文本（回复 <code>默认</code> 清除，<code>取消</code> 退出）：",
                markup,
            )
            return

        if short_field == "mi":
            self._config_sessions[chat_id] = {"sub_id": sub_id, "field": field, "message_id": message_id}
            markup = {
                "inline_keyboard": [
                    [
                        {"text": "3 条", "callback_data": f"cfgv:{sub_id}:mi:3"},
                        {"text": "5 条", "callback_data": f"cfgv:{sub_id}:mi:5"},
                        {"text": "8 条", "callback_data": f"cfgv:{sub_id}:mi:8"},
                        {"text": "10 条", "callback_data": f"cfgv:{sub_id}:mi:10"},
                    ],
                    [
                        {"text": "♾️ 不限(默认)", "callback_data": f"cfgv:{sub_id}:mi:off"},
                        {"text": "⬅️ 返回", "callback_data": f"cfgs:{sub_id}"},
                    ],
                ]
            }
            await self._edit_with_keyboard(
                chat_id, message_id,
                "📊 <b>设置每次推送最大条数 (max_items)</b>\n\n"
                "按评分从高到低截断，防止热点刷屏。\n"
                "点击预设或直接回复 1-50 的整数（回复 <code>不限</code> 恢复默认）：",
                markup,
            )
            return

        if short_field == "style":
            markup = {
                "inline_keyboard": [
                    [
                        {"text": "normal 标准", "callback_data": f"cfgv:{sub_id}:style:normal"},
                        {"text": "concise 极简", "callback_data": f"cfgv:{sub_id}:style:concise"},
                    ],
                    [
                        {"text": "detailed 深度", "callback_data": f"cfgv:{sub_id}:style:detailed"},
                        {"text": "humorous 幽默", "callback_data": f"cfgv:{sub_id}:style:humorous"},
                    ],
                    [{"text": "⬅️ 返回", "callback_data": f"cfgs:{sub_id}"}],
                ]
            }
            await self._edit_with_keyboard(
                chat_id, message_id,
                "🎨 <b>选择 AI 简报风格 (ai_style)</b>\n\n点击下方按钮立即生效：",
                markup,
            )
            return

        # Guided text input fields
        self._config_sessions[chat_id] = {"sub_id": sub_id, "field": field, "message_id": message_id}
        prompts = {
            "cron_expression": (
                "⏰ <b>修改定时 Cron 表达式</b>\n\n"
                "请回复 5 位 Cron 表达式（如 <code>0 8 * * *</code> 表示每天 8:00，<code>0 */4 * * *</code> 表示每 4 小时）。\n"
                "回复 <code>清除</code> 移除定时，回复 <code>取消</code> 退出："
            ),
            "rss_limit": (
                "📥 <b>修改 RSS 单轮抓取条数 (rss_limit)</b>\n\n"
                "请回复 1~50 之间的整数（回复 <code>取消</code> 退出）："
            ),
            "folo_limit": (
                "📥 <b>修改 Folo 单轮抓取条数 (folo_limit)</b>\n\n"
                "请回复 1~50 之间的整数，或回复 <code>默认</code> 恢复按视图自动限制："
            ),
            "default_source_limit": (
                "📊 <b>修改综合资讯池单源入选上限 (default_source_limit)</b>\n\n"
                "限制单个数据源在同一次汇总中最多入选几条（防单一高频源霸屏）。\n"
                "请回复 1~30 之间的整数，或回复 <code>不限</code> 取消限制："
            ),
            "scoring_rubric": (
                "📝 <b>自定义 Pass-1 评分标准 (scoring_rubric)</b>\n\n"
                "请回复你的关注重点与打分要求（如：<code>重点关注开源大模型发布、AI Agent 工程实践和推理优化，营销软文给 3 分以下</code>）。\n"
                "回复 <code>默认</code> 恢复内置标准，回复 <code>取消</code> 退出："
            ),
            "custom_kv": (
                "🔧 <b>高级配置修改 (key=value)</b>\n\n"
                "请回复 <code>键=值</code>（支持自动识别 true/false/数字/JSON；设为 <code>key=null</code> 可删除该键）。\n"
                "例如：<code>notify_when_filtered_empty=true</code>\n"
                "回复 <code>取消</code> 退出："
            ),
        }
        back_markup = {"inline_keyboard": [[{"text": "⬅️ 返回配置面板", "callback_data": f"cfgs:{sub_id}"}]]}
        await self._edit_with_keyboard(
            chat_id, message_id, prompts.get(field, "请输入新值（回复 取消 退出）："), back_markup
        )

    async def _handle_cfg_set_preset(self, cq_id: str, chat_id: int, message_id: int, sub_id: str = "", rest: str = ""):
        if ":" not in rest:
            await self._answer_callback(cq_id, "参数错误")
            return
        short_field, raw_val = rest.split(":", 1)
        field = self._CFG_SHORT_TO_FIELD.get(short_field)
        if not field:
            await self._answer_callback(cq_id, "未知配置项")
            return

        self._config_sessions.pop(chat_id, None)
        top_updates: Dict[str, Any] = {}
        config_updates: Dict[str, Any] = {}
        config_deletes: List[str] = []

        if field == "score_threshold":
            if raw_val == "off":
                config_deletes.append("score_threshold")
                banner = "✅ 已关闭评分阈值过滤"
            else:
                val = float(raw_val)
                config_updates["score_threshold"] = val
                banner = f"✅ 评分阈值已设为 <code>{val}</code>"
        elif field == "max_items":
            if raw_val == "off":
                config_deletes.append("max_items")
                banner = "✅ 最大条数已恢复默认"
            else:
                val = int(raw_val)
                config_updates["max_items"] = val
                banner = f"✅ 最大条数已设为 <code>{val}</code>"
        elif field == "ai_style":
            top_updates["ai_style"] = raw_val
            banner = f"✅ AI 风格已设为 <code>{html.escape(raw_val, quote=False)}</code>"
        elif field == "scoring_rubric":
            if raw_val == "off":
                config_deletes.append("scoring_rubric")
                banner = "✅ 评分标准已恢复默认"
            elif raw_val in self._RUBRIC_PRESETS:
                config_updates["scoring_rubric"] = self._RUBRIC_PRESETS[raw_val]
                banner = f"✅ 已套用评分标准模板 (<code>{raw_val}</code>)"
            else:
                await self._answer_callback(cq_id, "未知模板")
                return
        else:
            await self._answer_callback(cq_id, "不支持的预设")
            return

        updated, err = await self._apply_config_update(
            sub_id,
            top_updates=top_updates or None,
            config_updates=config_updates or None,
            config_deletes=config_deletes or None,
        )
        if err:
            await self._answer_callback(cq_id, f"更新失败: {err[:40]}")
            return
        await self._answer_callback(cq_id, "已保存")
        text, markup = self._render_config_panel(updated, banner=banner)
        await self._edit_with_keyboard(chat_id, message_id, text, markup)

    async def _handle_cfg_close(self, cq_id: str, chat_id: int, message_id: int):
        self._config_sessions.pop(chat_id, None)
        if hasattr(self, "_input_sessions"):
            self._input_sessions.pop(chat_id, None)
        await self._answer_callback(cq_id, "已关闭")
        await self._edit_message(chat_id, message_id, "✅ 操作面板已关闭。")

    # ------------------------------------------------------------------ #
    #  P0 + P1 Zero-Copy-ID Callback & Guided Input Handlers
    # ------------------------------------------------------------------ #

    async def _handle_sub_action(self, cq_id: str, chat_id: int, message_id: int, op: str = "", sub_id: str = ""):
        if op == "st":
            await self._answer_callback(cq_id)
            sub = await self._fetch_entity_by_id(sub_id)
            if not sub:
                await self._edit_message(chat_id, message_id, "❌ 规则或信息源不存在。")
                return
            text, markup = await self._render_sub_card(sub)
            await self._edit_with_keyboard(chat_id, message_id, text, markup)
            return

        if op == "tr":
            ent = await self._fetch_entity_by_id(sub_id)
            if ent and ent.get("_v2_kind") == "rule":
                res = await self._call_api("POST", f"/api/v1/digests/rules/{sub_id}/trigger", {"fetch_first": True})
                msg = f"推送完成（{len(res.get('item_ids') or [])}条）" if "id" in res else res.get("detail", "触发失败")
            else:
                res = await self._call_api("POST", f"/api/v1/sources/{sub_id}/fetch")
                msg = f"抓回 {res.get('fetched', 0)} / 新增 {res.get('inserted', 0)}" if "fetched" in res else res.get("detail", "抓取失败")
            await self._answer_callback(cq_id, f"⚡ {str(msg)[:45]}")
            sub = await self._fetch_entity_by_id(sub_id)
            if sub:
                text, markup = await self._render_sub_card(sub, banner=f"⚡ 已触发：{html.escape(str(msg), quote=False)}")
                await self._edit_with_keyboard(chat_id, message_id, text, markup)
            return

        if op == "rt":
            ent = await self._fetch_entity_by_id(sub_id)
            if ent and ent.get("_v2_kind") == "rule":
                res = await self._call_api("POST", f"/api/v1/digests/rules/{sub_id}/trigger", {"fetch_first": True})
                msg = f"重跑完成（{len(res.get('item_ids') or [])}条）" if "id" in res else res.get("detail", "重试失败")
            else:
                res = await self._call_api("POST", f"/api/v1/sources/{sub_id}/fetch")
                msg = f"重抓 {res.get('fetched', 0)} / 新增 {res.get('inserted', 0)}" if "fetched" in res else res.get("detail", "重试失败")
            await self._answer_callback(cq_id, f"🔄 {str(msg)[:45]}")
            sub = await self._fetch_entity_by_id(sub_id)
            if sub:
                text, markup = await self._render_sub_card(sub, banner=f"🔄 已重试：{html.escape(str(msg), quote=False)}")
                await self._edit_with_keyboard(chat_id, message_id, text, markup)
            return

        if op == "del":
            await self._answer_callback(cq_id)
            sub = await self._fetch_entity_by_id(sub_id)
            if not sub:
                await self._edit_message(chat_id, message_id, "❌ 规则或信息源不存在。")
                return
            await self._send_delete_confirm(chat_id, sub, edit_message_id=message_id)
            return

        if op == "tog":
            sub = await self._fetch_entity_by_id(sub_id)
            if not sub:
                await self._answer_callback(cq_id, "不存在")
                return
            new_enabled = sub.get("status") == "paused"
            if sub.get("_v2_kind") == "rule":
                updated_raw = await self._call_api("PUT", f"/api/v1/digests/rules/{sub_id}", {"enabled": new_enabled})
                updated = self._adapt_rule_for_bot(updated_raw) if updated_raw and "id" in updated_raw else None
            else:
                updated_raw = await self._call_api("PUT", f"/api/v1/sources/{sub_id}", {"enabled": new_enabled})
                updated = self._adapt_source_for_bot(updated_raw) if updated_raw and "id" in updated_raw else None
            if not updated:
                await self._answer_callback(cq_id, "切换状态失败")
                return
            label = "已恢复活跃" if new_enabled else "已暂停"
            await self._answer_callback(cq_id, label)
            text, markup = await self._render_sub_card(updated, banner=f"✅ {label}")
            await self._edit_with_keyboard(chat_id, message_id, text, markup)
            return

        if op == "hist":
            await self._answer_callback(cq_id)
            text, markup = await self._render_history_page(page=1, subscription_id=sub_id)
            await self._edit_with_keyboard(chat_id, message_id, text, markup)
            return

        if op == "trall":
            subs = await self._fetch_all_subscriptions()
            targets = [s for s in subs if s.get("status") not in ("paused", "cancelled")]
            ok_cnt = 0
            for s in targets:
                res = await self._call_api("POST", f"/api/v1/sources/{s['id']}/fetch")
                if res and "detail" not in res:
                    ok_cnt += 1
            await self._answer_callback(cq_id, f"已抓取 {ok_cnt}/{len(targets)} 个信息源")
            await self._edit_with_keyboard(
                chat_id, message_id,
                f"⚡ 已一键抓取 <b>{ok_cnt}/{len(targets)}</b> 个活跃信息源。",
                {"inline_keyboard": [[{"text": "📚 返回列表", "callback_data": "listp:1"}, {"text": "🏠 主菜单", "callback_data": "nav:menu"}]]},
            )
            return

        if op == "rtall":
            subs = await self._fetch_all_subscriptions()
            failed = [s for s in subs if s.get("status") in ("failed", "retrying", "cancelled")]
            ok_cnt = 0
            for s in failed:
                res = await self._call_api("POST", f"/api/v1/sources/{s['id']}/fetch")
                if res and "detail" not in res:
                    ok_cnt += 1
            await self._answer_callback(cq_id, f"已重试 {ok_cnt}/{len(failed)} 个异常源")
            await self._edit_with_keyboard(
                chat_id, message_id,
                f"🔄 已一键重抓 <b>{ok_cnt}/{len(failed)}</b> 个异常信息源。",
                {"inline_keyboard": [[{"text": "📚 返回列表", "callback_data": "listp:1"}, {"text": "🏠 主菜单", "callback_data": "nav:menu"}]]},
            )
            return

        await self._answer_callback(cq_id, "未知操作")

    async def _handle_list_page(self, cq_id: str, chat_id: int, message_id: int, page_str: str = "1"):
        await self._answer_callback(cq_id)
        try:
            page = int(page_str)
        except ValueError:
            page = 1
        items = await self._fetch_all_subscriptions()
        if not items:
            await self._edit_message(chat_id, message_id, "暂无订阅。")
            return
        text, markup = self._render_list_page(items, len(items), page=page)
        await self._edit_with_keyboard(chat_id, message_id, text, markup)

    async def _handle_history_page(self, cq_id: str, chat_id: int, message_id: int, page_str: str = "1", sub_id: str = ""):
        await self._answer_callback(cq_id)
        try:
            page = int(page_str)
        except ValueError:
            page = 1
        text, markup = await self._render_history_page(page=page, subscription_id=sub_id)
        await self._edit_with_keyboard(chat_id, message_id, text, markup)

    async def _handle_nav_action(self, cq_id: str, chat_id: int, message_id: int, target: str = ""):
        await self._answer_callback(cq_id)
        if target == "menu":
            text, markup = self._render_main_menu()
            await self._edit_with_keyboard(chat_id, message_id, text, markup)
        elif target == "list":
            items = await self._fetch_all_subscriptions()
            if not items:
                await self._edit_message(chat_id, message_id, "暂无订阅，先点击 /subscribe 创建。")
                return
            text, markup = self._render_list_page(items, len(items), page=1)
            await self._edit_with_keyboard(chat_id, message_id, text, markup)
        elif target == "trigger":
            await self._send_picker_for_op(
                chat_id, "tr", "⚡ <b>快捷触发订阅</b>\n\n点击任意订阅立即触发：",
                edit_message_id=message_id,
                extra_row=[{"text": "⚡ 一键触发全部活跃订阅", "callback_data": "act:trall:"}],
            )
        elif target == "config":
            rules = await self._fetch_all_rules()
            sources = await self._fetch_all_subscriptions()
            await self._send_picker_for_op(
                chat_id, "cfg", "⚙️ <b>修改推送规则 / 信息源配置</b>\n\n评分与富化请在「推送规则」中修改：",
                rules + sources,
                edit_message_id=message_id,
            )
        elif target == "retry":
            subs = await self._fetch_all_subscriptions()
            failed = [s for s in subs if s.get("status") in ("failed", "retrying", "cancelled")]
            if failed:
                await self._send_picker_for_op(
                    chat_id, "rt", f"🔄 <b>重试异常订阅</b>（共 {len(failed)} 个异常项）：",
                    failed, edit_message_id=message_id,
                    extra_row=[{"text": f"🔄 一键重试全部 {len(failed)} 个失败项", "callback_data": "act:rtall:"}],
                )
            else:
                await self._send_picker_for_op(
                    chat_id, "rt", "✅ 当前无失败订阅。如需手动重试可点选任意订阅：",
                    subs, edit_message_id=message_id,
                )
        elif target == "history":
            text, markup = await self._render_history_page(page=1)
            await self._edit_with_keyboard(chat_id, message_id, text, markup)
        elif target in ("health", "health_refresh"):
            text, markup = await self._render_health_panel()
            await self._edit_with_keyboard(chat_id, message_id, text, markup)
        elif target == "rag":
            await self._cmd_rag(chat_id, [])
        elif target == "subscribe":
            await self._cmd_subscribe(chat_id, [])
        elif target == "addrss":
            await self._cmd_add_rss(chat_id, [])
        elif target == "presets":
            self._subscribe_sessions.pop(chat_id, None)
            await self._render_presets_picker(chat_id, edit_message_id=message_id)

    async def _render_presets_picker(self, chat_id: int, *, edit_message_id: Optional[int] = None):
        data = await self._call_api("GET", "/api/v1/sources/presets")
        items = (data or {}).get("items") or []
        if not items:
            msg = "当前没有可用的预设模板。"
            if edit_message_id:
                await self._edit_message(chat_id, edit_message_id, msg)
            else:
                await self._send_text(chat_id, msg)
            return

        lines = ["✨ <b>精选信息源预设</b>\n\n点击任意预设即可一键创建：\n"]
        rows: List[List[dict]] = []
        for p in items[:10]:
            pid = str(p.get("id", ""))
            pname = str(p.get("name", pid))
            pdesc = str(p.get("description", ""))
            pcron = p.get("fetch_cron") or "手动触发"
            lines.append(
                f"• <b>{html.escape(pname, quote=False)}</b> — {html.escape(pdesc, quote=False)} (⏰ {html.escape(str(pcron), quote=False)})"
            )
            rows.append([{"text": f"✨ 创建：{pname[:24]}", "callback_data": f"pre:{pid}"}])

        rows.append([
            {"text": "🏠 主菜单", "callback_data": "nav:menu"},
            {"text": "❌ 关闭", "callback_data": "cfgx:"},
        ])
        text = "\n".join(lines)
        markup = {"inline_keyboard": rows}
        if edit_message_id:
            await self._edit_with_keyboard(chat_id, edit_message_id, text, markup)
        else:
            await self._send_with_keyboard(chat_id, text, markup)

    async def _handle_preset_create(self, cq_id: str, chat_id: int, message_id: int, preset_id: str = ""):
        if not preset_id:
            await self._answer_callback(cq_id, "无效预设")
            return
        await self._answer_callback(cq_id, "正在从预设创建...")
        created = await self._call_api("POST", "/api/v1/sources/from-preset", {"preset_id": preset_id})
        if not created or "detail" in created or not created.get("id"):
            err = str((created or {}).get("detail", "创建失败"))[:120]
            await self._edit_message(chat_id, message_id, f"❌ 从预设创建失败：{html.escape(err, quote=False)}")
            return

        sid = created["id"]
        sname = html.escape(str(created.get("name", preset_id)), quote=False)
        stype = html.escape(str(created.get("provider", "")), quote=False)
        cron = html.escape(str(created.get("fetch_cron") or "无"), quote=False)
        text = (
            f"✅ <b>已从预设创建订阅</b>\n\n"
            f"名称: <b>{sname}</b>\n"
            f"类型: <code>{stype}</code> | Cron: <code>{cron}</code>\n"
            f"ID: <code>{sid[:8]}…</code>"
        )
        markup = {
            "inline_keyboard": [
                [
                    {"text": "⚡ 立即触发", "callback_data": f"act:tr:{sid}"},
                    {"text": "⚙️ 修改配置", "callback_data": f"cfgs:{sid}"},
                ],
                [
                    {"text": "✨ 再选一个预设", "callback_data": "nav:presets"},
                    {"text": "📚 订阅列表", "callback_data": "listp:1"},
                ],
            ]
        }
        await self._edit_with_keyboard(chat_id, message_id, text, markup)

    async def _handle_subscribe_button(self, cq_id: str, chat_id: int, message_id: int, value: str = ""):
        await self._answer_callback(cq_id)
        if value == "cancel":
            self._subscribe_sessions.pop(chat_id, None)
            await self._edit_message(chat_id, message_id, "已取消创建订阅。")
            return
        if chat_id not in self._subscribe_sessions:
            await self._edit_message(chat_id, message_id, "创建会话已过期，请重新发送 /subscribe。")
            return
        await self._handle_subscribe_conversation(chat_id, value)

    async def _handle_guided_input(self, chat_id: int, text: str):
        session = self._input_sessions.pop(chat_id, None)
        if not session:
            return
        raw = text.strip()
        if raw.lower() in ("cancel", "取消", "退出"):
            await self._send_text(chat_id, "已取消操作。")
            return
        mode = session.get("mode")
        if mode == "rag":
            await self._run_rag_query(chat_id, raw)
        elif mode == "addrss":
            await self._cmd_add_rss(chat_id, raw.split())

    async def _handle_config_conversation(self, chat_id: int, text: str):
        session = self._config_sessions.get(chat_id)
        if not session:
            return

        val_text = text.strip()
        if val_text.lower() in ("cancel", "取消", "退出"):
            self._config_sessions.pop(chat_id, None)
            await self._send_text(chat_id, "已取消本次配置修改。")
            return

        sub_id = session["sub_id"]
        field = session["field"]
        top_updates: Dict[str, Any] = {}
        config_updates: Dict[str, Any] = {}
        config_deletes: List[str] = []
        banner = ""

        if field == "score_threshold":
            if val_text.lower() in ("off", "none", "null", "关闭", "清除"):
                config_deletes.append("score_threshold")
                banner = "✅ 已关闭评分阈值过滤"
            else:
                try:
                    num = round(float(val_text), 2)
                    if not (0.0 <= num <= 10.0):
                        raise ValueError
                except ValueError:
                    await self._send_text(chat_id, "❌ 请输入 0~10 之间的数字（如 7.0），或回复 <code>关闭</code>。")
                    return
                config_updates["score_threshold"] = num
                banner = f"✅ 评分阈值已设为 <code>{num}</code>"

        elif field in ("max_items", "rss_limit", "folo_limit", "default_source_limit"):
            if val_text.lower() in ("off", "none", "null", "默认", "不限", "清除"):
                config_deletes.append(field)
                banner = f"✅ <code>{field}</code> 已恢复默认"
            else:
                try:
                    num = int(val_text)
                    if not (1 <= num <= 50):
                        raise ValueError
                except ValueError:
                    await self._send_text(chat_id, "❌ 请输入 1~50 之间的整数（或回复 <code>默认</code> / <code>取消</code>）。")
                    return
                config_updates[field] = num
                banner = f"✅ <code>{field}</code> 已设为 <code>{num}</code>"

        elif field == "cron_expression":
            if val_text.lower() in ("off", "none", "null", "清除", "无"):
                top_updates["cron_expression"] = None
                banner = "✅ 已清除定时 Cron"
            else:
                from croniter import croniter
                if not croniter.is_valid(val_text):
                    await self._send_text(chat_id, "❌ 无效的 Cron 表达式，示例：<code>0 8 * * *</code>（每天 8 点），或回复 <code>清除</code>。")
                    return
                top_updates["cron_expression"] = val_text
                banner = f"✅ 定时 Cron 已设为 <code>{html.escape(val_text, quote=False)}</code>"

        elif field == "scoring_rubric":
            if val_text.lower() in ("off", "none", "null", "默认", "清除"):
                config_deletes.append("scoring_rubric")
                banner = "✅ 评分标准已恢复默认"
            else:
                config_updates["scoring_rubric"] = val_text[:800]
                banner = "✅ 自定义评分标准已保存"

        elif field == "custom_kv":
            if "=" not in val_text:
                await self._send_text(chat_id, "❌ 格式应为 <code>key=value</code>（例如 <code>score_threshold=7.5</code>），或回复 <code>取消</code>。")
                return
            k, v_raw = val_text.split("=", 1)
            k = k.strip()
            v_raw = v_raw.strip()
            if not k:
                await self._send_text(chat_id, "❌ 键名不能为空。")
                return
            if v_raw.lower() == "null":
                config_deletes.append(k)
                banner = f"✅ 已删除配置项 <code>{html.escape(k, quote=False)}</code>"
            else:
                try:
                    parsed_v = json.loads(v_raw)
                except json.JSONDecodeError:
                    parsed_v = v_raw
                config_updates[k] = parsed_v
                banner = f"✅ 已设置 <code>{html.escape(k, quote=False)} = {html.escape(str(parsed_v)[:60], quote=False)}</code>"
        else:
            self._config_sessions.pop(chat_id, None)
            await self._send_text(chat_id, "❌ 未知的配置项。")
            return

        updated, err = await self._apply_config_update(
            sub_id,
            top_updates=top_updates or None,
            config_updates=config_updates or None,
            config_deletes=config_deletes or None,
        )
        self._config_sessions.pop(chat_id, None)
        if err:
            await self._send_text(chat_id, f"❌ 保存失败: {html.escape(err, quote=False)}")
            return

        panel_text, markup = self._render_config_panel(updated, banner=banner)
        await self._send_with_keyboard(chat_id, panel_text, markup)
