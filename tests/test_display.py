import pytest
import json
from unittest.mock import AsyncMock, patch, MagicMock

from app.services.ai_service import STYLE_PRESETS, AIService
from app.services.notification_service import NotificationService
from app.services.telegram_polling import TelegramPolling, STYLE_CYCLE


class TestStylePresets:
    """Test AI style prompt structure and grounding constraints."""

    def test_style_presets_structure(self):
        """Verify all 8 STYLE_PRESETS keys exist with valid prompt/temperature/max_tokens."""
        expected_keys = {
            "concise", "normal", "detailed", "humorous",
            "en_concise", "en_normal", "en_detailed", "en_humorous",
        }
        assert set(STYLE_PRESETS.keys()) == expected_keys, (
            f"Expected {expected_keys}, got {set(STYLE_PRESETS.keys())}"
        )

        temp_map = {
            "concise": 0.3, "normal": 0.4, "detailed": 0.5, "humorous": 0.7,
            "en_concise": 0.3, "en_normal": 0.4, "en_detailed": 0.5, "en_humorous": 0.7,
        }
        for key, expected_temp in temp_map.items():
            preset = STYLE_PRESETS[key]
            assert "prompt" in preset, f"{key} missing 'prompt'"
            assert isinstance(preset["prompt"], str), f"{key} prompt not a string"
            assert len(preset["prompt"]) > 50, f"{key} prompt too short"
            assert preset.get("temperature") == expected_temp, (
                f"{key} temperature {preset.get('temperature')} != {expected_temp}"
            )
            assert "max_tokens" in preset, f"{key} missing max_tokens"

    def test_style_presets_grounding(self):
        """Verify each zh prompt contains data-grounding keywords; en prompts contain English equivalents."""
        zh_keys = ["concise", "normal", "detailed", "humorous"]
        en_keys = ["en_concise", "en_normal", "en_detailed", "en_humorous"]

        for key in zh_keys:
            prompt = STYLE_PRESETS[key]["prompt"]
            assert "数据列表" in prompt or "上面的数据" in prompt, (
                f"{key} prompt missing data-grounding constraint (数据列表/上面的数据)"
            )
            assert "不得编造" in prompt, f"{key} prompt missing '不得编造' constraint"
            assert "{data_str}" in prompt, f"{key} prompt missing {{data_str}} placeholder"

        for key in en_keys:
            prompt = STYLE_PRESETS[key]["prompt"]
            assert "the data below" in prompt.lower() or "list of" in prompt.lower() or "data list" in prompt.lower(), (
                f"{key} prompt missing reference to provided data"
            )
            assert "not fabricate" in prompt.lower() or "don't fabricate" in prompt.lower() or "do not fabricate" in prompt.lower(), (
                f"{key} prompt missing 'do not fabricate' constraint"
            )
            assert "{data_str}" in prompt, f"{key} prompt missing {{data_str}} placeholder"


class TestNotificationService:
    """Test notification flow restructuring."""

    def test_notification_keyboard_buttons(self):
        """Verify _build_inline_keyboard returns exactly 2 buttons with correct callback_data."""
        svc = NotificationService()
        keyboard = svc._build_inline_keyboard("sub-123", "normal")

        assert "inline_keyboard" in keyboard
        rows = keyboard["inline_keyboard"]
        assert len(rows) == 1, f"Expected 1 row, got {len(rows)}"
        buttons = rows[0]
        assert len(buttons) == 2, f"Expected 2 buttons, got {len(buttons)}"

        # Button 1: 换风格
        assert buttons[0]["text"] == "🔄 换风格"
        assert buttons[0]["callback_data"] == "change_style:sub-123:normal"

        # Button 2: 查看图片
        assert buttons[1]["text"] == "🖼 查看图片"
        assert buttons[1]["callback_data"] == "show_images:sub-123"

    def test_notification_keyboard_no_sub_id(self):
        """Verify empty keyboard when sub_id is empty."""
        svc = NotificationService()
        keyboard = svc._build_inline_keyboard("", "normal")
        assert keyboard == {"inline_keyboard": []}

    def test_telegraph_link_inline(self):
        """Verify _send_summary_text includes Telegraph URL in text, not in keyboard."""
        svc = NotificationService()
        with patch.object(svc, "_call_telegram_api", new_callable=AsyncMock) as mock_call:
            mock_call.return_value = {"success": True, "message_id": 42}
            # We don't await this; instead inspect what _call_telegram_api was called with
            import asyncio
            asyncio.run(svc._send_summary_text(
                chat_id="-100123",
                bot_token="test:token",
                sub_id="sub-1",
                source="测试源",
                total=5,
                ai_summary="今日热点新闻摘要",
                telegraph_url="https://telegra.ph/test-123",
                style="normal",
            ))

            call_kwargs = mock_call.call_args[0][0]
            # Telegraph URL should appear in text
            assert "telegra.ph/test-123" in call_kwargs.get("text", ""), (
                "Telegraph URL not found in message text"
            )
            # Telegraph URL should NOT be in reply_markup
            reply_markup = call_kwargs.get("reply_markup", {})
            inline_kb = reply_markup.get("inline_keyboard", [])
            for row in inline_kb:
                for btn in row:
                    assert "telegra.ph" not in btn.get("url", ""), (
                        "Telegraph URL found in keyboard, should be inline in text"
                    )

    def test_notification_no_media_group_auto(self):
        """Verify _send_telegram_notification no longer calls _send_media_group."""
        svc = NotificationService()
        with patch.object(svc, "_send_summary_text", new_callable=AsyncMock) as mock_text, \
             patch.object(svc, "_send_media_group", new_callable=AsyncMock) as mock_media, \
             patch.object(svc, "_call_telegram_api", new_callable=AsyncMock) as mock_call, \
             patch.object(svc, "_create_telegraph_page", new_callable=AsyncMock) as mock_telegraph:

            mock_text.return_value = {"success": True, "message_id": 1}
            mock_telegraph.return_value = "https://telegra.ph/test"
            mock_call.return_value = {"success": True, "message_id": 1}

            import asyncio
            result = asyncio.run(svc._send_telegram_notification({
                "type": "telegram",
                "subscription_id": "sub-1",
                "ai_style": "normal",
                "data": {
                    "items": [{"title": "Test", "hot": "100", "image": "https://example.com/img.jpg"}],
                    "source": "测试",
                    "total": 1,
                    "ai_summary": "测试摘要",
                },
            }))

            # _send_media_group should NOT have been called
            mock_media.assert_not_called()
            # _send_summary_text should have been called once
            mock_text.assert_called_once()
            # media_result should not be in the return dict
            assert "media_result" not in result, "media_result still in return dict"

    def test_notification_send_media_group_preserved(self):
        """Verify _send_media_group still exists and is functional for callback use."""
        svc = NotificationService()
        assert hasattr(svc, "_send_media_group"), "_send_media_group was removed!"
        assert callable(svc._send_media_group), "_send_media_group is not callable"


class TestTelegramPolling:
    """Test Telegram polling callback handlers and keyboard layout."""

    @pytest.mark.asyncio
    async def test_polling_build_keyboard(self):
        """Verify telegram_polling's _build_keyboard returns 2-button layout."""
        polling = TelegramPolling()
        # Mock the bot_token to avoid initialization issues
        polling.bot_token = "test:token"

        keyboard = polling._build_keyboard("sub-456", "detailed")
        assert "inline_keyboard" in keyboard
        rows = keyboard["inline_keyboard"]
        assert len(rows) == 1, f"Expected 1 row, got {len(rows)}"
        buttons = rows[0]
        assert len(buttons) == 2, f"Expected 2 buttons, got {len(buttons)}"

        assert buttons[0]["text"] == "🔄 换风格"
        assert buttons[0]["callback_data"] == "change_style:sub-456:detailed"
        assert buttons[1]["text"] == "🖼 查看图片"
        assert buttons[1]["callback_data"] == "show_images:sub-456"

    @pytest.mark.asyncio
    async def test_polling_build_keyboard_no_sub_id(self):
        """Verify empty keyboard when sub_id is empty."""
        polling = TelegramPolling()
        polling.bot_token = "test:token"
        keyboard = polling._build_keyboard("", "normal")
        assert keyboard == {"inline_keyboard": []}

    def test_style_cycle_order(self):
        """Verify style cycling: normal→humorous→detailed→concise→normal."""
        assert STYLE_CYCLE == ["normal", "humorous", "detailed", "concise"], (
            f"STYLE_CYCLE order wrong: {STYLE_CYCLE}"
        )

    @pytest.mark.asyncio
    async def test_polling_change_style_cycle(self):
        """Verify style cycling logic: each style advances to the next in cycle."""
        polling = TelegramPolling()
        polling.bot_token = "test:token"

        # Test cycle transitions
        assert STYLE_CYCLE.index("normal") == 0
        assert STYLE_CYCLE.index("humorous") == 1
        assert STYLE_CYCLE.index("detailed") == 2
        assert STYLE_CYCLE.index("concise") == 3

        # Verify wrap-around: after "concise", next is "normal"
        last_idx = STYLE_CYCLE.index("concise")
        next_idx = (last_idx + 1) % len(STYLE_CYCLE)
        assert STYLE_CYCLE[next_idx] == "normal", "Style cycle should wrap to normal after concise"

    @pytest.mark.asyncio
    async def test_polling_show_images_handler_called(self):
        """Verify _handle_update recognizes show_images callback and routes to handler."""
        polling = TelegramPolling()
        polling.bot_token = "test:token"
        polling._session = MagicMock()

        # Spy on _handle_show_images
        with patch.object(polling, "_handle_show_images", new_callable=AsyncMock) as mock_handler, \
             patch.object(polling, "_answer_callback", new_callable=AsyncMock):

            await polling._handle_update({
                "callback_query": {
                    "id": "cq-1",
                    "data": "show_images:sub-789",
                    "message": {"chat": {"id": -100123}, "message_id": 101},
                }
            })

            mock_handler.assert_called_once_with("cq-1", -100123, 101, "sub-789")

    @pytest.mark.asyncio
    async def test_polling_show_images_sends_media_group(self):
        """Verify _handle_show_images calls sendMediaGroup with correct media payload."""
        polling = TelegramPolling()
        polling.bot_token = "test:token"
        polling._session = MagicMock()

        mock_items = [
            {"title": "新闻1", "hot": "100", "image": "https://example.com/img1.jpg", "url": "https://example.com/1"},
            {"title": "新闻2", "hot": "80", "image": "https://example.com/img2.jpg", "url": ""},
        ]

        with patch("app.services.telegram_polling.redis_client.get_history_ids", new_callable=AsyncMock) as mock_ids, \
             patch("app.services.telegram_polling.redis_client.get_history_item", new_callable=AsyncMock) as mock_item, \
             patch.object(polling, "_send_message", new_callable=AsyncMock) as mock_send, \
             patch.object(polling, "_answer_callback", new_callable=AsyncMock):

            mock_ids.return_value = ["hist-1"]
            mock_item.return_value = {"items": mock_items}

            # Mock HTTP session POST
            mock_resp = MagicMock()
            mock_resp.__aenter__.return_value.json = AsyncMock(return_value={"ok": True, "result": [{"message_id": 1}]})
            polling._session.post.return_value = mock_resp

            await polling._handle_show_images("cq-1", -100123, 101, "sub-789")

            # Should have called sendMediaGroup
            polling._session.post.assert_called_once()
            call_url = polling._session.post.call_args[0][0]
            assert "sendMediaGroup" in call_url, f"Expected sendMediaGroup, got {call_url}"
            call_json = polling._session.post.call_args[1]["json"]
            assert len(call_json["media"]) == 2, f"Expected 2 media items, got {len(call_json['media'])}"

    @pytest.mark.asyncio
    async def test_polling_change_style_handler_routes(self):
        """Verify _handle_update routes change_style to _handle_change_style."""
        polling = TelegramPolling()
        polling.bot_token = "test:token"
        polling._session = MagicMock()

        with patch.object(polling, "_handle_change_style", new_callable=AsyncMock) as mock_handler, \
             patch.object(polling, "_answer_callback", new_callable=AsyncMock):

            await polling._handle_update({
                "callback_query": {
                    "id": "cq-2",
                    "data": "change_style:sub-1:normal",
                    "message": {"chat": {"id": -100456}, "message_id": 202},
                }
            })

            mock_handler.assert_called_once_with("cq-2", -100456, 202, "sub-1", "normal")
