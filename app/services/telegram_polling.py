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
        # {chat_id: {"step": str, "data": dict}} — 交互式创建订阅的会话状态
        self._subscribe_sessions: Dict[int, Dict] = {}

    async def start(self):
        if not self.bot_token:
            logger.info("Telegram未配置，跳过轮询")
            return
        self._session = aiohttp.ClientSession()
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
            return await resp.json()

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
            "/help \u2014 \u6b64\u5e2e\u52a9",
        ]
        await self._send_text(chat_id, "\n".join(lines))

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
            style = s.get("ai_style", "normal")
            status = s.get("status", "unknown")
            lines.append(f"\u2022 <b>{name}</b>\n  ID: {sid}\n  {style} | {status}")
        await self._send_text(chat_id, "\n".join(lines))

    async def _cmd_status(self, chat_id: int, args: list):
        if not args:
            await self._send_text(chat_id, "\u7528\u6cd5\uff1a/status &lt;\u8ba2\u9605ID&gt;")
            return
        data = await self._call_api("GET", f"/api/v1/subscriptions/{args[0]}")
        if "detail" in data:
            await self._send_text(chat_id, f"\u8ba2\u9605\u4e0d\u5b58\u5728: {data['detail']}")
            return
        lines = [
            f"<b>{data.get('name', '')}</b>",
            f"ID: {data['id']}",
            f"Status: {data.get('status', '?')}",
            f"Type: {data.get('type', '?')}",
            f"Style: {data.get('ai_style', 'normal')}",
            f"Retry: {data.get('retry_count', 0)}/{data.get('max_retries', 3)}",
            f"Created: {data.get('created_at', '')[:10]}",
        ]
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
        data = await self._call_api("DELETE", f"/api/v1/subscriptions/{args[0]}")
        if "detail" in data:
            await self._send_text(chat_id, f"\u5220\u9664\u5931\u8d25: {data['detail']}")
        else:
            await self._send_text(chat_id, f"\u5df2\u5220\u9664: {args[0]}")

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
        data = await self._call_api("POST", "/api/v1/rag/query", {"question": question, "top_k": 3})
        answer = data.get("answer", "\u67e5\u8be2\u5931\u8d25")
        sources = data.get("sources", [])
        lines = [f"<b>RAG \u67e5\u8be2\u7ed3\u679c</b>\n", answer]
        if sources:
            lines.append(f"\n\u6765\u6e90: {', '.join(s['source'] for s in sources)}")
            lines.append(f"Token: {data.get('tokens_used', 0)}")
        await self._send_text(chat_id, "\n".join(lines))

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

    async def _cmd_subscribe(self, chat_id: int, args: list):
        """启动交互式创建订阅（一步步问参数）"""
        self._subscribe_sessions[chat_id] = {"step": "ask_name", "data": {}}
        await self._send_text(chat_id,
            "<b>\u521b\u5efa\u8ba2\u9605</b> \u2014 \u6b65\u9aa4 1/4\n\n"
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
                "<b>\u521b\u5efa\u8ba2\u9605</b> \u2014 \u6b65\u9aa4 2/4\n\n"
                "\u8bf7\u8f93\u5165\u8ba2\u9605\u7c7b\u578b\uff1a\n"
                "news  (\u65b0\u95fb\u8ba2\u9605\uff0c\u9ed8\u8ba4\u77e5\u4e4e\u70ed\u699c)\n"
                "weather  (\u5929\u6c14)\n"
                "stock  (\u80a1\u7968)\n"
                "reminder  (\u63d0\u9192)\n"
                "custom  (\u81ea\u5b9a\u4e49)\n\n"
                "\u56de\u590d\u4e00\u4e2a\u7c7b\u578b\u540d\u79f0\uff0c\u6216\u76f4\u63a5\u56de\u590d 1-5")

        elif step == "ask_type":
            type_map = {"1": "news", "2": "weather", "3": "stock", "4": "reminder", "5": "custom"}
            t = type_map.get(text.strip(), text.strip().lower())
            if t not in ("news", "weather", "stock", "reminder", "custom"):
                await self._send_text(chat_id, "\u65e0\u6548\u7c7b\u578b\uff0c\u8bf7\u56de\u590d\uff1anews / weather / stock / reminder / custom")
                return
            session["data"]["type"] = t
            session["step"] = "ask_style"
            await self._send_text(chat_id,
                "<b>\u521b\u5efa\u8ba2\u9605</b> \u2014 \u6b65\u9aa4 3/4\n\n"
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
                "<b>\u521b\u5efa\u8ba2\u9605</b> \u2014 \u6b65\u9aa4 4/4\n\n"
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
            # 所有参数收齐，调用 API 创建
            body = {
                "name": session["data"]["name"],
                "type": session["data"]["type"],
                "config": {"source": "zhihu_hotlist"} if session["data"]["type"] == "news" else {},
                "notification_method": session["data"]["notification_method"],
                "ai_style": session["data"]["ai_style"],
            }
            del self._subscribe_sessions[chat_id]
            data = await self._call_api("POST", "/api/v1/subscriptions/", body)
            if "detail" in data:
                await self._send_text(chat_id, f"\u521b\u5efa\u5931\u8d25: {data['detail']}")
            else:
                sid = data["id"]
                await self._send_text(chat_id,
                    f"\u2705 <b>\u8ba2\u9605\u5df2\u521b\u5efa</b>\n\n"
                    f"\u540d\u79f0: {body['name']}\n"
                    f"\u7c7b\u578b: {body['type']}\n"
                    f"\u98ce\u683c: {body['ai_style']}\n"
                    f"\u901a\u77e5: {body['notification_method']}\n"
                    f"ID: <code>{sid}</code>\n\n"
                    f"/trigger {sid} \u89e6\u53d1\u6d4b\u8bd5\n"
                    f"/list \u67e5\u770b\u5217\u8868")
