"""Unit tests for Telegram /config interactive subscription configuration flow."""

from unittest.mock import AsyncMock, MagicMock
import pytest

from app.services.telegram_polling import TelegramPolling


def _make_polling(chat_id: int = 123456) -> TelegramPolling:
    tp = TelegramPolling()
    tp.bot_token = "test:token"
    tp.chat_id = str(chat_id)
    tp._session = MagicMock()
    tp._answer_callback = AsyncMock()
    tp._send_text = AsyncMock()
    tp._send_with_keyboard = AsyncMock(return_value=900)
    tp._edit_with_keyboard = AsyncMock()
    tp._edit_message = AsyncMock()
    return tp


SAMPLE_SUB = {
    "id": "12345678-1234-1234-1234-1234567890ab",
    "name": "AI 科技 RSS",
    "type": "rss",
    "ai_style": "normal",
    "notification_method": "telegram",
    "cron_expression": "0 8 * * *",
    "config": {
        "feed_url": "https://example.com/feed.xml",
        "rss_limit": 10,
        "folo_token": "super_secret_token_value",
    },
}


class TestTelegramConfigCommand:
    @pytest.mark.asyncio
    async def test_config_no_args_lists_subscriptions_with_safe_callback_data(self):
        tp = _make_polling()
        tp._call_api = AsyncMock(return_value={"items": [SAMPLE_SUB]})

        await tp._handle_update({"message": {"chat": {"id": 123456}, "text": "/config"}})

        tp._send_with_keyboard.assert_awaited_once()
        text, markup = tp._send_with_keyboard.await_args.args[1:3]
        assert "修改订阅配置" in text
        cb = markup["inline_keyboard"][0][0]["callback_data"]
        assert cb == f"cfgs:{SAMPLE_SUB['id']}"
        assert len(cb.encode("utf-8")) <= 64

    @pytest.mark.asyncio
    async def test_config_with_prefix_opens_panel_and_masks_tokens(self):
        tp = _make_polling()

        async def fake_api(method, path, body=None):
            if path.endswith("/12345678"):
                return {"detail": "订阅不存在"}
            if path.startswith("/api/v1/subscriptions/?"):
                return {"items": [SAMPLE_SUB]}
            raise AssertionError(path)

        tp._call_api = fake_api
        await tp._handle_update({"message": {"chat": {"id": 123456}, "text": "/config 12345678"}})

        tp._send_with_keyboard.assert_awaited_once()
        text, markup = tp._send_with_keyboard.await_args.args[1:3]
        assert "AI 科技 RSS" in text
        assert "super_secret_token_value" not in text
        assert "supe***" in text
        # Verify every button callback_data fits within Telegram's 64-byte limit
        for row in markup["inline_keyboard"]:
            for btn in row:
                assert len(btn["callback_data"].encode("utf-8")) <= 64

    @pytest.mark.asyncio
    async def test_toggle_dedup_seen_updates_via_put(self):
        tp = _make_polling()
        captured_put = {}

        async def fake_api(method, path, body=None):
            if method == "GET":
                return dict(SAMPLE_SUB, config=dict(SAMPLE_SUB["config"]))
            if method == "PUT":
                captured_put["path"] = path
                captured_put["body"] = body
                return dict(SAMPLE_SUB, config=body["config"])
            raise AssertionError((method, path))

        tp._call_api = fake_api
        await tp._handle_update({
            "callback_query": {
                "id": "cq-1",
                "data": f"cfgt:{SAMPLE_SUB['id']}:ds",
                "message": {"chat": {"id": 123456}, "message_id": 500},
            }
        })

        assert captured_put["path"] == f"/api/v1/subscriptions/{SAMPLE_SUB['id']}"
        assert captured_put["body"]["config"]["dedup_seen"] is True
        # Existing config keys preserved
        assert captured_put["body"]["config"]["feed_url"] == "https://example.com/feed.xml"
        tp._edit_with_keyboard.assert_awaited_once()
        assert "已开启" in tp._edit_with_keyboard.await_args.args[2]

    @pytest.mark.asyncio
    async def test_preset_score_threshold_and_ai_style(self):
        tp = _make_polling()
        put_bodies = []

        async def fake_api(method, path, body=None):
            if method == "GET":
                return dict(SAMPLE_SUB, config=dict(SAMPLE_SUB["config"]))
            if method == "PUT":
                put_bodies.append(body)
                merged = dict(SAMPLE_SUB)
                merged.update(body)
                return merged
            raise AssertionError((method, path))

        tp._call_api = fake_api

        # Preset score_threshold=7.5
        await tp._handle_update({
            "callback_query": {
                "id": "cq-2",
                "data": f"cfgv:{SAMPLE_SUB['id']}:st:7.5",
                "message": {"chat": {"id": 123456}, "message_id": 501},
            }
        })
        assert put_bodies[-1]["config"]["score_threshold"] == 7.5

        # Preset ai_style=concise
        await tp._handle_update({
            "callback_query": {
                "id": "cq-3",
                "data": f"cfgv:{SAMPLE_SUB['id']}:style:concise",
                "message": {"chat": {"id": 123456}, "message_id": 501},
            }
        })
        assert put_bodies[-1]["ai_style"] == "concise"

    @pytest.mark.asyncio
    async def test_guided_conversation_validates_and_saves_cron_and_kv(self):
        tp = _make_polling()
        put_bodies = []

        async def fake_api(method, path, body=None):
            if method == "GET":
                return dict(SAMPLE_SUB, config=dict(SAMPLE_SUB["config"]))
            if method == "PUT":
                put_bodies.append(body)
                merged = dict(SAMPLE_SUB)
                merged.update(body)
                return merged
            raise AssertionError((method, path))

        tp._call_api = fake_api

        # 1. Start cron input session
        await tp._handle_update({
            "callback_query": {
                "id": "cq-4",
                "data": f"cfgf:{SAMPLE_SUB['id']}:cron",
                "message": {"chat": {"id": 123456}, "message_id": 502},
            }
        })
        assert 123456 in tp._config_sessions

        # Invalid cron rejected without closing session
        await tp._handle_update({"message": {"chat": {"id": 123456}, "text": "not-a-cron"}})
        assert 123456 in tp._config_sessions
        assert "无效的 Cron" in tp._send_text.await_args.args[1]

        # Valid cron saved and session cleared
        await tp._handle_update({"message": {"chat": {"id": 123456}, "text": "30 9 * * *"}})
        assert 123456 not in tp._config_sessions
        assert put_bodies[-1]["cron_expression"] == "30 9 * * *"

        # 2. Custom key=value parses boolean and deletes on null
        tp._config_sessions[123456] = {"sub_id": SAMPLE_SUB["id"], "field": "custom_kv", "message_id": 503}
        await tp._handle_update({"message": {"chat": {"id": 123456}, "text": "notify_when_filtered_empty=true"}})
        assert put_bodies[-1]["config"]["notify_when_filtered_empty"] is True

        tp._config_sessions[123456] = {"sub_id": SAMPLE_SUB["id"], "field": "custom_kv", "message_id": 503}
        await tp._handle_update({"message": {"chat": {"id": 123456}, "text": "rss_limit=null"}})
        assert "rss_limit" not in put_bodies[-1]["config"]

        # 3. Cancel exits cleanly
        tp._config_sessions[123456] = {"sub_id": SAMPLE_SUB["id"], "field": "score_threshold", "message_id": 504}
        await tp._handle_update({"message": {"chat": {"id": 123456}, "text": "取消"}})
        assert 123456 not in tp._config_sessions
