"""Unit tests for P0+P1 zero-copy-ID Telegram Bot UX upgrades."""

from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from app.core.config import settings
from app.services.notification_service import NotificationService, _build_failure_message_text
from app.services.telegram_polling import TelegramPolling


def _make_polling(chat_id: int = 123456) -> TelegramPolling:
    tp = TelegramPolling()
    tp.bot_token = "test:token"
    tp.chat_id = str(chat_id)
    tp._session = MagicMock()
    tp._answer_callback = AsyncMock()
    tp._send_text = AsyncMock()
    tp._send_text_with_return = AsyncMock(return_value=800)
    tp._send_with_keyboard = AsyncMock(return_value=900)
    tp._edit_with_keyboard = AsyncMock()
    tp._edit_message = AsyncMock()
    return tp


SUBS = [
    {
        "id": "11111111-1111-1111-1111-111111111111",
        "name": "知乎热榜",
        "type": "news",
        "status": "active",
        "ai_style": "normal",
        "notification_method": "telegram",
        "cron_expression": "0 8 * * *",
        "retry_count": 0,
        "max_retries": 3,
        "created_at": "2026-12-01T00:00:00",
        "config": {"source": "zhihu_hotlist", "score_threshold": 7.0, "dedup_seen": True},
    },
    {
        "id": "22222222-2222-2222-2222-222222222222",
        "name": "科技 RSS",
        "type": "rss",
        "status": "failed",
        "ai_style": "concise",
        "notification_method": "telegram",
        "cron_expression": None,
        "retry_count": 3,
        "max_retries": 3,
        "created_at": "2026-12-02T00:00:00",
        "config": {"feed_url": "https://example.com/rss", "extract_full_text": True},
    },
]


def _assert_all_callbacks_fit_64_bytes(markup: dict) -> None:
    for row in markup.get("inline_keyboard", []):
        for btn in row:
            cb = btn.get("callback_data")
            if cb is not None:
                assert len(cb.encode("utf-8")) <= 64, f"callback_data too long: {cb}"


class TestTelegramP0ZeroCopyId:
    @pytest.mark.asyncio
    async def test_menu_and_interactive_list_and_sub_card(self):
        tp = _make_polling()
        tp._call_api = AsyncMock(side_effect=lambda m, p, b=None: (
            {"total": 2, "items": SUBS} if p.startswith("/api/v1/subscriptions/") and "1111" not in p
            else SUBS[0]
        ))

        await tp._handle_update({"message": {"chat": {"id": 123456}, "text": "/menu"}})
        menu_text, menu_kb = tp._send_with_keyboard.await_args.args[1:3]
        assert "主控面板" in menu_text
        _assert_all_callbacks_fit_64_bytes(menu_kb)

        await tp._handle_update({"message": {"chat": {"id": 123456}, "text": "/list"}})
        list_text, list_kb = tp._send_with_keyboard.await_args.args[1:3]
        assert "知乎热榜" in list_text
        assert "科技 RSS" in list_text
        _assert_all_callbacks_fit_64_bytes(list_kb)

        # Tap subscription button -> opens single-subscription action card
        await tp._handle_update({
            "callback_query": {
                "id": "cq-card",
                "data": f"act:st:{SUBS[0]['id']}",
                "message": {"chat": {"id": 123456}, "message_id": 900},
            }
        })
        card_text, card_kb = tp._edit_with_keyboard.await_args.args[2:4]
        assert "评分≥7.0" in card_text
        assert "持久去重" in card_text
        _assert_all_callbacks_fit_64_bytes(card_kb)
        all_cbs = [b["callback_data"] for row in card_kb["inline_keyboard"] for b in row]
        assert f"act:tr:{SUBS[0]['id']}" in all_cbs
        assert f"cfgs:{SUBS[0]['id']}" in all_cbs
        assert f"act:tog:{SUBS[0]['id']}" in all_cbs
        assert f"act:del:{SUBS[0]['id']}" in all_cbs

    @pytest.mark.asyncio
    async def test_no_arg_trigger_and_retry_show_pickers_and_fuzzy_name_works(self):
        tp = _make_polling()

        async def fake_api(method, path, body=None):
            if method == "GET" and path.startswith("/api/v1/subscriptions/?"):
                return {"total": 2, "items": SUBS}
            if method == "GET" and path == "/api/v1/subscriptions/知乎":
                return {"detail": "订阅不存在"}
            if method == "POST" and path.endswith("/trigger"):
                return {"message": "订阅已触发"}
            return {}

        tp._call_api = fake_api

        # No-arg /trigger -> shows picker with trigger-all button
        await tp._handle_update({"message": {"chat": {"id": 123456}, "text": "/trigger"}})
        _, tr_kb = tp._send_with_keyboard.await_args.args[1:3]
        all_cbs = [b["callback_data"] for row in tr_kb["inline_keyboard"] for b in row]
        assert "act:trall:" in all_cbs

        # No-arg /retry -> prioritizes failed subscription + retry-all button
        await tp._handle_update({"message": {"chat": {"id": 123456}, "text": "/retry"}})
        retry_text, retry_kb = tp._send_with_keyboard.await_args.args[1:3]
        assert "1 个异常项" in retry_text
        retry_cbs = [b["callback_data"] for row in retry_kb["inline_keyboard"] for b in row]
        assert f"act:rt:{SUBS[1]['id']}" in retry_cbs
        assert "act:rtall:" in retry_cbs

        # Fuzzy name match: /trigger 知乎
        await tp._handle_update({"message": {"chat": {"id": 123456}, "text": "/trigger 知乎"}})
        assert "知乎热榜" in tp._send_text.await_args.args[1]

    @pytest.mark.asyncio
    async def test_pause_resume_toggle_updates_status(self):
        tp = _make_polling()
        put_calls = []

        async def fake_api(method, path, body=None):
            if method == "GET":
                return dict(SUBS[0])
            if method == "PUT":
                put_calls.append(body)
                return {**SUBS[0], "status": body["status"]}
            return {}

        tp._call_api = fake_api
        await tp._handle_update({
            "callback_query": {
                "id": "cq-tog",
                "data": f"act:tog:{SUBS[0]['id']}",
                "message": {"chat": {"id": 123456}, "message_id": 901},
            }
        })
        assert put_calls == [{"status": "paused"}]
        assert "已暂停" in tp._edit_with_keyboard.await_args.args[2]

    @pytest.mark.asyncio
    async def test_failure_alert_includes_inline_action_buttons(self):
        svc = NotificationService()
        failure_html = _build_failure_message_text("科技 RSS", "rss", "exception", "timeout", 3)
        payload = {
            "subscription_id": SUBS[1]["id"],
            "type": "telegram",
            "data": {
                "source": "科技 RSS",
                "total": 0,
                "items": [],
                "ai_summary": failure_html,
                "skip_ai": True,
                "is_failure_notification": True,
            },
        }
        with patch.object(settings, "TELEGRAM_BOT_TOKEN", "bot:tok"), \
             patch.object(settings, "TELEGRAM_CHAT_ID", "123456"), \
             patch.object(svc, "_call_telegram_api", new_callable=AsyncMock, return_value={"success": True, "message_id": 1}) as mock_tg:
            await svc.send_notification(payload)

        sent_payload = mock_tg.await_args.args[0]
        kb = sent_payload["reply_markup"]
        _assert_all_callbacks_fit_64_bytes(kb)
        cbs = [b["callback_data"] for row in kb["inline_keyboard"] for b in row]
        assert f"act:rt:{SUBS[1]['id']}" in cbs
        assert f"cfgs:{SUBS[1]['id']}" in cbs
        assert f"act:st:{SUBS[1]['id']}" in cbs


class TestTelegramP1Upgrades:
    @pytest.mark.asyncio
    async def test_history_pagination_and_telegraph_link(self):
        tp = _make_polling()
        tp._call_api = AsyncMock(return_value={
            "total": 12,
            "items": [{
                "source": "知乎热榜",
                "created_at": "2026-12-12T08:00:00",
                "subscription_id": SUBS[0]["id"],
                "ai_summary": "今日热点摘要内容",
                "telegraph_url": "https://telegra.ph/test-hist",
            }],
        })

        await tp._handle_update({"message": {"chat": {"id": 123456}, "text": "/history"}})
        text, kb = tp._send_with_keyboard.await_args.args[1:3]
        assert "telegra.ph/test-hist" in text
        assert SUBS[0]["id"] not in text  # No raw UUID wall
        _assert_all_callbacks_fit_64_bytes(kb)
        cbs = [b["callback_data"] for row in kb["inline_keyboard"] for b in row]
        assert "histp:2:" in cbs

    @pytest.mark.asyncio
    async def test_rag_guided_input_and_health_shows_ai_usage(self):
        tp = _make_polling()
        tp._call_api = AsyncMock(side_effect=lambda m, p, b=None: (
            {"answer": "AI 回答结果", "sources": [{"source": "知乎热榜"}], "tokens_used": 120}
            if p == "/api/v1/rag/query"
            else (
                {"status": "healthy", "redis_connected": True, "queue_status": {"subscription_queue": 0, "notification_queue": 0}, "uptime": 3660}
                if p == "/api/v1/health/"
                else {"ai_usage": {"total_calls": 5, "total_errors": 0, "total_tokens": 2500, "by_tier_model": {"scoring:qwen3.5:9b": {"calls": 3, "total_tokens": 900}}}}
            )
        ))

        # No-arg /rag enters guided input mode
        await tp._handle_update({"message": {"chat": {"id": 123456}, "text": "/rag"}})
        assert 123456 in tp._input_sessions

        # Plain text runs RAG query
        await tp._handle_update({"message": {"chat": {"id": 123456}, "text": "最近AI新闻"}})
        assert 123456 not in tp._input_sessions
        assert "AI 回答结果" in tp._edit_with_keyboard.await_args.args[2]

        # /health shows AI usage tokens & refresh button
        await tp._handle_update({"message": {"chat": {"id": 123456}, "text": "/health"}})
        h_text, h_kb = tp._send_with_keyboard.await_args.args[1:3]
        assert "2,500" in h_text
        assert "scoring:qwen3.5:9b" in h_text
        _assert_all_callbacks_fit_64_bytes(h_kb)

    @pytest.mark.asyncio
    async def test_subscribe_inline_buttons_drive_wizard_and_cancel(self):
        tp = _make_polling()
        await tp._handle_update({"message": {"chat": {"id": 123456}, "text": "/subscribe 我的科技源"}})
        assert tp._subscribe_sessions[123456]["step"] == "ask_type"
        assert tp._subscribe_sessions[123456]["data"]["name"] == "我的科技源"

        # Tap 'news' button
        await tp._handle_update({
            "callback_query": {
                "id": "cq-sub-1",
                "data": "subb:news",
                "message": {"chat": {"id": 123456}, "message_id": 910},
            }
        })
        assert tp._subscribe_sessions[123456]["step"] == "ask_news_source"

        # Tap cancel button
        await tp._handle_update({
            "callback_query": {
                "id": "cq-sub-2",
                "data": "subb:cancel",
                "message": {"chat": {"id": 123456}, "message_id": 911},
            }
        })
        assert 123456 not in tp._subscribe_sessions
