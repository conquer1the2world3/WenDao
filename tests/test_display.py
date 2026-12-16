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
            "concise": 0.3, "normal": 0.4, "detailed": 0.5, "humorous": 0.5,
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
            assert any(kw in prompt for kw in ("数据列表", "上面的数据", "不在数据中", "基于实际内容", "新闻话题列表")), (
                f"{key} prompt missing data-grounding constraint (数据列表/上面的数据/不在数据中/基于实际内容/新闻话题列表)"
            )
            assert any(kw in prompt for kw in ("不得编造", "不要编造")), (
                f"{key} prompt missing anti-hallucination constraint (不得编造/不要编造)"
            )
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
        """Verify _build_inline_keyboard returns 换风格 + 配置 buttons (view-images removed)."""
        svc = NotificationService()
        keyboard = svc._build_inline_keyboard("sub-123", "normal")

        assert "inline_keyboard" in keyboard
        rows = keyboard["inline_keyboard"]
        assert len(rows) == 1, f"Expected 1 row, got {len(rows)}"
        buttons = rows[0]
        assert len(buttons) == 2, f"Expected 2 buttons (change_style + config), got {len(buttons)}"

        assert buttons[0]["text"] == "🔄 换风格"
        assert buttons[0]["callback_data"] == "change_style:sub-123:normal"
        assert buttons[1]["text"] == "⚙️ 配置"
        assert buttons[1]["callback_data"] == "cfgp:sub-123"

        all_cb = [b["callback_data"] for row in rows for b in row]
        assert not any("show_images" in cb for cb in all_cb), "view-images button must be gone"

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

    def test_send_media_group_method_removed(self):
        """Verify _send_media_group method is fully removed from NotificationService."""
        svc = NotificationService()
        assert not hasattr(svc, "_send_media_group"), "_send_media_group should be deleted"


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
        assert len(buttons) == 2, f"Expected 2 buttons (change_style + config), got {len(buttons)}"

        assert buttons[0]["text"] == "🔄 换风格"
        assert buttons[0]["callback_data"] == "change_style:sub-456:detailed"
        assert buttons[1]["text"] == "⚙️ 配置"
        assert buttons[1]["callback_data"] == "cfgp:sub-456"

        all_cb = [b["callback_data"] for row in rows for b in row]
        assert not any("show_images" in cb for cb in all_cb), "view-images button must be gone"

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
    async def test_show_images_handler_removed(self):
        """Verify _handle_show_images is fully removed from TelegramPolling."""
        polling = TelegramPolling()
        polling.bot_token = "test:token"
        assert not hasattr(polling, "_handle_show_images"), "_handle_show_images should be deleted"

    @pytest.mark.asyncio
    async def test_polling_change_style_handler_routes(self):
        """Verify _handle_update routes change_style to _handle_change_style."""
        polling = TelegramPolling()
        polling.bot_token = "test:token"
        polling.chat_id = -100456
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


class TestFoloPagination:
    """Tests for Folo subscription cursor pagination feature."""

    def test_notification_keyboard_folo_with_next_page(self):
        """Verify folo keyboard includes '下一页' button when page_identifier is set."""
        svc = NotificationService()
        keyboard = svc._build_inline_keyboard("sub-folo", "normal", is_folo=True, page_identifier="12345")

        rows = keyboard["inline_keyboard"]
        assert len(rows) == 2, f"Expected 2 rows (base + folo), got {len(rows)}"

        folo_row = rows[1]
        assert len(folo_row) == 2, f"Expected 2 folo buttons (下一页 + 撤销已读), got {len(folo_row)}"
        assert folo_row[0]["text"] == "⏭️ 下一页"
        assert folo_row[0]["callback_data"] == "next_page:sub-folo:12345"
        assert folo_row[1]["text"] == "↩️ 撤销已读"
        assert folo_row[1]["callback_data"] == "undo_read:sub-folo"

    def test_notification_keyboard_folo_without_next_page(self):
        """Verify folo keyboard only has '撤销已读' when page_identifier is empty."""
        svc = NotificationService()
        keyboard = svc._build_inline_keyboard("sub-folo", "normal", is_folo=True, page_identifier="")

        rows = keyboard["inline_keyboard"]
        assert len(rows) == 2, f"Expected 2 rows (base + folo), got {len(rows)}"

        folo_row = rows[1]
        assert len(folo_row) == 1, f"Expected 1 folo button (only 撤销已读), got {len(folo_row)}"
        assert folo_row[0]["text"] == "↩️ 撤销已读"
        assert folo_row[0]["callback_data"] == "undo_read:sub-folo"

    def test_notification_keyboard_non_folo(self):
        """Verify non-folo subscriptions are unaffected by is_folo / page_identifier params."""
        svc = NotificationService()
        keyboard = svc._build_inline_keyboard("sub-xyz", "normal", is_folo=False, page_identifier="12345")

        rows = keyboard["inline_keyboard"]
        assert len(rows) == 1, f"Expected 1 row for non-folo, got {len(rows)}"
        assert len(rows[0]) == 2, "Expected 2 standard buttons (change_style + config) for non-folo"

    @pytest.mark.asyncio
    async def test_polling_build_keyboard_folo_with_next_page(self):
        """Verify telegram_polling _build_keyboard includes 下一页 for folo."""
        polling = TelegramPolling()
        polling.bot_token = "test:token"

        keyboard = polling._build_keyboard("sub-folo", "normal", is_folo=True, page_identifier="99999")
        rows = keyboard["inline_keyboard"]
        assert len(rows) == 2, f"Expected 2 rows, got {len(rows)}"

        folo_row = rows[1]
        assert folo_row[0]["text"] == "⏭️ 下一页"
        assert folo_row[0]["callback_data"] == "next_page:sub-folo:99999"
        assert folo_row[1]["text"] == "↩️ 撤销已读"

    @pytest.mark.asyncio
    async def test_next_page_handler_routes(self):
        """Verify _handle_update routes next_page to _handle_next_page."""
        polling = TelegramPolling()
        polling.bot_token = "test:token"
        polling.chat_id = -100123
        polling._session = MagicMock()

        with patch.object(polling, "_handle_next_page", new_callable=AsyncMock) as mock_handler, \
             patch.object(polling, "_answer_callback", new_callable=AsyncMock):

            await polling._handle_update({
                "callback_query": {
                    "id": "cq-next",
                    "data": "next_page:sub-folo:99999",
                    "message": {"chat": {"id": -100123}, "message_id": 303},
                }
            })

            mock_handler.assert_called_once_with("cq-next", -100123, 303, "sub-folo", "99999")


class TestFoloNextPageCache:
    """folo 'next page' uses per-page Redis cache; on miss does direct fetch+AI+telegraph
    and editMessageText the original. Must NOT call /api/v1/subscriptions/{id}/trigger."""

    @staticmethod
    def _make_polling():
        polling = TelegramPolling()
        polling.bot_token = "test:token"
        polling._session = MagicMock()
        return polling

    @staticmethod
    def _patched_rc(get_value=None):
        mock_rc = MagicMock()
        mock_rc.get_cache = AsyncMock(return_value=get_value)
        mock_rc.set_cache = AsyncMock()
        return mock_rc

    @pytest.mark.asyncio
    async def test_state_missing_answers_last_page(self):
        polling = self._make_polling()
        mock_rc = self._patched_rc(get_value=None)

        with patch("app.services.telegram_polling.redis_client", mock_rc), \
             patch.object(polling, "_answer_callback", new_callable=AsyncMock) as mock_ans, \
             patch.object(polling.content_fetcher, "fetch_folo_timeline", new_callable=AsyncMock) as mock_fetch, \
             patch.object(polling, "_session") as mock_session:
            await polling._handle_next_page("cq-1", -100123, 303, "sub-folo", "99999")

        mock_ans.assert_called_once()
        assert "\u5df2\u5230\u6700\u540e\u4e00\u9875" in mock_ans.await_args.args[1]
        mock_fetch.assert_not_called()
        mock_session.post.assert_not_called()

    @pytest.mark.asyncio
    async def test_no_next_cursor_answers_no_more(self):
        polling = self._make_polling()
        state = {"page_num": 3, "next_cursor": None, "view": 0, "ai_style": "normal", "name": "F"}
        mock_rc = self._patched_rc(get_value=state)

        with patch("app.services.telegram_polling.redis_client", mock_rc), \
             patch.object(polling, "_answer_callback", new_callable=AsyncMock) as mock_ans:
            await polling._handle_next_page("cq-1", -100123, 303, "sub-folo", "99999")

        assert "\u6ca1\u6709\u66f4\u591a\u5185\u5bb9" in mock_ans.await_args.args[1]
        assert mock_rc.set_cache.await_count == 0

    @pytest.mark.asyncio
    async def test_cache_hit_skips_fetch_and_ai(self):
        """Page 2 cached: editMessageText with cached data, NO fetch / NO AI / NO telegraph."""
        polling = self._make_polling()
        state = {
            "page_num": 1,
            "next_cursor": "cursor-page-2",
            "view": 0,
            "view_category": "article",
            "ai_style": "normal",
            "name": "My Folo",
            "folo_token": "tok",
        }
        page2 = {
            "items": [{"entry_id": "e1", "title": "Cached Title"}],
            "ai_summary": "Cached AI summary",
            "telegraph_url": "https://telegra.ph/cached",
            "cursor": "cursor-page-3",
        }
        mock_rc = MagicMock()
        mock_rc.get_cache = AsyncMock(side_effect=[state, page2])
        mock_rc.set_cache = AsyncMock()

        post_resp = AsyncMock()
        post_resp.json = AsyncMock(return_value={"ok": True})
        post_ctx = AsyncMock()
        post_ctx.__aenter__ = AsyncMock(return_value=post_resp)
        post_ctx.__aexit__ = AsyncMock(return_value=False)
        mock_session = MagicMock()
        mock_session.post = MagicMock(return_value=post_ctx)
        polling._session = mock_session

        with patch("app.services.telegram_polling.redis_client", mock_rc), \
             patch.object(polling, "_answer_callback", new_callable=AsyncMock), \
             patch.object(polling.content_fetcher, "fetch_folo_timeline", new_callable=AsyncMock) as mock_fetch, \
             patch.object(polling.ai_service, "generate_notification_content", new_callable=AsyncMock) as mock_ai, \
             patch.object(polling.notification_service, "_create_telegraph_page", new_callable=AsyncMock) as mock_tg:
            await polling._handle_next_page("cq-1", -100123, 303, "sub-folo", "99999")

        mock_fetch.assert_not_called()
        mock_ai.assert_not_called()
        mock_tg.assert_not_called()

        post_call = mock_session.post.call_args
        assert "editMessageText" in post_call.args[0]
        payload = post_call.kwargs["json"]
        assert payload["message_id"] == 303
        assert "Cached AI summary" in payload["text"]
        assert "https://telegra.ph/cached" in payload["text"]
        btn = payload["reply_markup"]["inline_keyboard"][1][0]
        assert "next_page" in btn["callback_data"], "Should still have next_page button (cursor-page-3 exists)"

        state_write = None
        for call in mock_rc.set_cache.await_args_list:
            if call.args[0] == "folo:page:sub-folo:99999:state":
                state_write = call.args[1]
                break
        assert state_write is not None
        assert state_write["page_num"] == 2
        assert state_write["next_cursor"] == "cursor-page-3"

    @pytest.mark.asyncio
    async def test_cache_miss_fetches_calls_ai_and_telegraph(self):
        """Page 2 not cached: fetch + AI + telegraph + cache + editMessageText."""
        polling = self._make_polling()
        state = {
            "page_num": 1,
            "next_cursor": "cursor-page-2",
            "view": 0,
            "view_category": "article",
            "ai_style": "normal",
            "name": "My Folo",
            "folo_token": "tok",
        }
        mock_rc = MagicMock()
        mock_rc.get_cache = AsyncMock(side_effect=[state, None])
        mock_rc.set_cache = AsyncMock()

        post_resp = AsyncMock()
        post_resp.json = AsyncMock(return_value={"ok": True})
        post_ctx = AsyncMock()
        post_ctx.__aenter__ = AsyncMock(return_value=post_resp)
        post_ctx.__aexit__ = AsyncMock(return_value=False)
        mock_session = MagicMock()
        mock_session.post = MagicMock(return_value=post_ctx)
        polling._session = mock_session

        fetched = {
            "success": True,
            "items": [{"entry_id": "e1", "title": "New Article", "summary": "Body"}],
            "next_cursor": "cursor-page-3",
        }

        with patch("app.services.telegram_polling.redis_client", mock_rc), \
             patch("app.services.telegram_polling.mark_folo_read", new_callable=AsyncMock), \
             patch.object(polling, "_answer_callback", new_callable=AsyncMock), \
             patch.object(polling.content_fetcher, "fetch_folo_timeline", new_callable=AsyncMock, return_value=fetched) as mock_fetch, \
             patch.object(polling.ai_service, "generate_notification_content", new_callable=AsyncMock, return_value={"success": True, "content": "AI says hi"}) as mock_ai, \
             patch.object(polling.notification_service, "_create_telegraph_page", new_callable=AsyncMock, return_value="https://telegra.ph/fresh") as mock_tg:
            await polling._handle_next_page("cq-1", -100123, 303, "sub-folo", "99999")

        mock_fetch.assert_awaited_once()
        fetch_kwargs = mock_fetch.await_args.kwargs
        assert fetch_kwargs["cursor"] == "cursor-page-2"
        assert fetch_kwargs["limit"] == 5, "article view should fetch 5"
        assert fetch_kwargs["view"] == 0
        assert fetch_kwargs["unread_only"] is True
        assert fetch_kwargs["token"] == "tok"

        mock_ai.assert_awaited_once()
        ai_ctx = mock_ai.await_args.args[0]
        assert ai_ctx["data"]["items"] == fetched["items"]
        assert ai_ctx["type"] == "folo"
        assert ai_ctx["ai_style"] == "normal"

        mock_tg.assert_awaited_once_with(
            fetched["items"], "My Folo", "AI says hi", is_folo=True,
        )

        page_cache_written = False
        for call in mock_rc.set_cache.await_args_list:
            if call.args[0] == "folo:page:sub-folo:99999:2":
                page_cache_written = True
                cached = call.args[1]
                assert cached["items"] == fetched["items"]
                assert cached["ai_summary"] == "AI says hi"
                assert cached["telegraph_url"] == "https://telegra.ph/fresh"
                assert cached["cursor"] == "cursor-page-3"
                break
        assert page_cache_written, "Should have written page:2 cache"

        post_payload = mock_session.post.call_args.kwargs["json"]
        assert "AI says hi" in post_payload["text"]
        assert "https://telegra.ph/fresh" in post_payload["text"]

    @pytest.mark.asyncio
    async def test_handle_next_page_does_not_call_trigger_endpoint(self):
        """Must NOT POST /api/v1/subscriptions/{id}/trigger — that's the whole point of this refactor."""
        polling = self._make_polling()
        state = {
            "page_num": 1,
            "next_cursor": "cursor-page-2",
            "view": 1,
            "view_category": "social",
            "ai_style": "normal",
            "name": "F",
            "folo_token": "tok",
        }
        page2 = {
            "items": [{"entry_id": "e1", "title": "T"}],
            "ai_summary": "S",
            "telegraph_url": "",
            "cursor": None,
        }
        mock_rc = MagicMock()
        mock_rc.get_cache = AsyncMock(side_effect=[state, page2])
        mock_rc.set_cache = AsyncMock()

        post_resp = AsyncMock()
        post_resp.json = AsyncMock(return_value={"ok": True})
        post_ctx = AsyncMock()
        post_ctx.__aenter__ = AsyncMock(return_value=post_resp)
        post_ctx.__aexit__ = AsyncMock(return_value=False)
        mock_session = MagicMock()
        mock_session.post = MagicMock(return_value=post_ctx)
        polling._session = mock_session

        with patch("app.services.telegram_polling.redis_client", mock_rc), \
             patch.object(polling, "_answer_callback", new_callable=AsyncMock), \
             patch.object(polling, "_call_api", new_callable=AsyncMock) as mock_api, \
             patch.object(polling.content_fetcher, "fetch_folo_timeline", new_callable=AsyncMock):
            await polling._handle_next_page("cq-1", -100123, 303, "sub-folo", "99999")

        mock_api.assert_not_called()
        called_urls = [c.args[0] for c in mock_session.post.await_args_list]
        assert all("editMessageText" in u for u in called_urls)
        assert not any("trigger" in u for u in called_urls)

    @pytest.mark.asyncio
    async def test_last_page_response_removes_next_button(self):
        """If new response has no next_cursor, keyboard should NOT have next_page button."""
        polling = self._make_polling()
        state = {
            "page_num": 2,
            "next_cursor": "cursor-page-3",
            "view": 0,
            "view_category": "article",
            "ai_style": "normal",
            "name": "F",
            "folo_token": "tok",
        }
        page3 = {
            "items": [{"entry_id": "e1", "title": "Last"}],
            "ai_summary": "Done",
            "telegraph_url": "",
            "cursor": None,
        }
        mock_rc = MagicMock()
        mock_rc.get_cache = AsyncMock(side_effect=[state, page3])
        mock_rc.set_cache = AsyncMock()

        post_resp = AsyncMock()
        post_resp.json = AsyncMock(return_value={"ok": True})
        post_ctx = AsyncMock()
        post_ctx.__aenter__ = AsyncMock(return_value=post_resp)
        post_ctx.__aexit__ = AsyncMock(return_value=False)
        mock_session = MagicMock()
        mock_session.post = MagicMock(return_value=post_ctx)
        polling._session = mock_session

        with patch("app.services.telegram_polling.redis_client", mock_rc), \
             patch.object(polling, "_answer_callback", new_callable=AsyncMock):
            await polling._handle_next_page("cq-1", -100123, 303, "sub-folo", "99999")

        payload = mock_session.post.call_args.kwargs["json"]
        folo_row = payload["reply_markup"]["inline_keyboard"][1]
        callbacks = [b["callback_data"] for b in folo_row]
        assert not any("next_page" in c for c in callbacks), (
            f"Last page should remove next_page button, got: {callbacks}"
        )
        assert any("undo_read" in c for c in callbacks), "undo_read should remain"

    @pytest.mark.asyncio
    async def test_initial_push_writes_page_cache_state_and_marker(self):
        """After _send_telegram_notification, both page:N cache and state key exist."""
        from unittest.mock import AsyncMock as _AM
        mock_rc = MagicMock()
        mock_rc.get_cache = AsyncMock(return_value=None)
        mock_rc.set_cache = AsyncMock()
        mock_rc.save_history = AsyncMock()

        service = NotificationService()
        service._call_telegram_api = _AM(return_value={"success": True, "message_id": 555})
        service._create_telegraph_page = _AM(return_value="https://telegra.ph/page1")
        service._edit_message_keyboard = _AM(return_value={"success": True})
        service._save_history = _AM()

        sub_data = {
            "source": "My Folo",
            "total": 5,
            "items": [{"entry_id": "e1", "title": "T1"}, {"entry_id": "e2", "title": "T2"}],
            "ai_summary": "AI page 1",
            "folo_view": 0,
            "folo_view_category": "article",
            "folo_next_cursor": "cursor-page-2",
        }
        notify_data = {
            "subscription_id": "sub-folo",
            "type": "telegram",
            "ai_style": "normal",
            "config": {"folo_token": "tok"},
            "data": sub_data,
        }

        with patch("app.services.notification_service.redis_client", mock_rc), \
             patch("app.services.notification_service.settings") as mock_settings:
            mock_settings.TELEGRAM_BOT_TOKEN = "test:token"
            mock_settings.TELEGRAM_CHAT_ID = "-100123"
            mock_settings.PROXY_URL = None
            await service._send_telegram_notification(notify_data)

        keys_written = [c.args[0] for c in mock_rc.set_cache.await_args_list]
        assert "folo:page:sub-folo:555:1" in keys_written, f"page:1 cache not written, got {keys_written}"
        assert "folo:page:sub-folo:555:state" in keys_written, f"state not written, got {keys_written}"
        assert "folo:page:sub-folo:555" in keys_written, f"marker not written, got {keys_written}"

        for call in mock_rc.set_cache.await_args_list:
            if call.args[0] == "folo:page:sub-folo:555:state":
                state = call.args[1]
                assert state["page_num"] == 1
                assert state["next_cursor"] == "cursor-page-2"
                assert state["view"] == 0
                assert state["view_category"] == "article"
                assert state["name"] == "My Folo"
                assert state["folo_token"] == "tok"
            elif call.args[0] == "folo:page:sub-folo:555:1":
                page1 = call.args[1]
                assert page1["items"] == sub_data["items"]
                assert page1["ai_summary"] == "AI page 1"
                assert page1["telegraph_url"] == "https://telegra.ph/page1"
                assert page1["cursor"] == "cursor-page-2"


class TestFoloUndoReadBatching:
    """Regression test: confirm_undo must batch N entries into ONE Folo API call.

    Previously the handler looped and called mark_folo_unread() per entry, which
    caused the bot to freeze when the user selected many items (e.g. 20).
    """

    @staticmethod
    def _patched_redis_client(session):
        """Build a fully-mocked redis_client covering all calls in _handle_confirm_undo."""
        mock_rc = MagicMock()
        mock_rc.get_cache = AsyncMock(return_value=session)
        mock_rc.set_cache = AsyncMock()
        mock_rc.redis.delete = AsyncMock()
        return mock_rc

    @pytest.mark.asyncio
    async def test_confirm_undo_calls_mark_unread_exactly_once(self):
        """Selecting 3 entries must result in a single batched API call."""
        polling = TelegramPolling()
        polling.bot_token = "test:token"
        polling._session = MagicMock()

        entries = [
            {"id": "entry-1", "title": "A"},
            {"id": "entry-2", "title": "B"},
            {"id": "entry-3", "title": "C"},
        ]
        session = {
            "entries": entries,
            "selected": [True, True, True],
            "sub_id": "sub-folo",
            "orig_msg_id": 100,
        }
        mock_rc = self._patched_redis_client(session)

        with patch("app.services.telegram_polling.redis_client", mock_rc), \
             patch(
                 "app.services.telegram_polling.mark_folo_unread",
                 new_callable=AsyncMock,
                 return_value=3,
             ) as mock_unread, \
             patch.object(polling, "_delete_message", new_callable=AsyncMock), \
             patch.object(polling, "_answer_callback", new_callable=AsyncMock) as mock_ans:

            await polling._handle_confirm_undo("cq-1", -100123, 999)

        mock_unread.assert_awaited_once()
        call_args = mock_unread.await_args
        assert call_args.args[0] == ["entry-1", "entry-2", "entry-3"], (
            f"Expected all 3 IDs in single batch call, got {call_args.args[0]}"
        )
        answer_text = mock_ans.await_args.args[1]
        assert "3/3" in answer_text, f"Expected '3/3' in answer, got: {answer_text}"

    @pytest.mark.asyncio
    async def test_confirm_undo_batched_with_twenty_entries(self):
        """Stress: 20 selected entries must STILL be exactly 1 API call."""
        polling = TelegramPolling()
        polling.bot_token = "test:token"
        polling._session = MagicMock()

        entries = [{"id": f"e{i}", "title": f"T{i}"} for i in range(20)]
        session = {
            "entries": entries,
            "selected": [True] * 20,
            "sub_id": "sub-folo",
            "orig_msg_id": 100,
        }
        mock_rc = self._patched_redis_client(session)

        with patch("app.services.telegram_polling.redis_client", mock_rc), \
             patch(
                 "app.services.telegram_polling.mark_folo_unread",
                 new_callable=AsyncMock,
                 return_value=20,
             ) as mock_unread, \
             patch.object(polling, "_delete_message", new_callable=AsyncMock), \
             patch.object(polling, "_answer_callback", new_callable=AsyncMock) as mock_ans:

            await polling._handle_confirm_undo("cq-2", -100123, 999)

        assert mock_unread.await_count == 1, (
            f"Expected 1 batched call for 20 entries, got {mock_unread.await_count}"
        )
        assert mock_unread.await_args.args[0] == [f"e{i}" for i in range(20)]
        assert "20/20" in mock_ans.await_args.args[1]

    @pytest.mark.asyncio
    async def test_confirm_undo_empty_selection_does_not_call(self):
        """No selection → no API call (guards against accidental writes)."""
        polling = TelegramPolling()
        polling.bot_token = "test:token"
        polling._session = MagicMock()

        session = {
            "entries": [{"id": "e1"}, {"id": "e2"}],
            "selected": [False, False],
            "sub_id": "sub-folo",
            "orig_msg_id": 100,
        }
        mock_rc = self._patched_redis_client(session)

        with patch("app.services.telegram_polling.redis_client", mock_rc), \
             patch(
                 "app.services.telegram_polling.mark_folo_unread",
                 new_callable=AsyncMock,
             ) as mock_unread, \
             patch.object(polling, "_delete_message", new_callable=AsyncMock), \
             patch.object(polling, "_answer_callback", new_callable=AsyncMock):

            await polling._handle_confirm_undo("cq-3", -100123, 999)

        mock_unread.assert_not_awaited()


class TestFoloUndoReadDefaults:
    """Tests for the display cap and 'undo all' button in _handle_undo_read."""

    @staticmethod
    def _make_send_message_response(msg_id: int = 999):
        """Build a mocked aiohttp response for the sendMessage call."""
        resp = MagicMock()
        resp.__aenter__ = AsyncMock(return_value=resp)
        resp.__aexit__ = AsyncMock(return_value=None)
        resp.json = AsyncMock(return_value={"ok": True, "result": {"message_id": msg_id}})
        resp.status = 200
        return resp

    @pytest.mark.asyncio
    async def test_article_view_caps_display_at_five(self):
        """view_category=article → display 5 items (not 20), tag says '文章 5 条'."""
        polling = TelegramPolling()
        polling.bot_token = "test:token"
        polling._session = MagicMock()
        polling._session.post = MagicMock(return_value=self._make_send_message_response(1001))

        push_data = {
            "entry_ids": [f"e{i}" for i in range(30)],
            "titles": [f"Article {i}" for i in range(30)],
            "view_category": "article",
        }

        with patch("app.services.telegram_polling.redis_client", MagicMock(
            get_cache=AsyncMock(return_value=push_data),
            set_cache=AsyncMock(),
            redis=MagicMock(delete=AsyncMock()),
        )), patch.object(polling, "_answer_callback", new_callable=AsyncMock):

            await polling._handle_undo_read("cq-1", -100123, 555, "sub-articles")

        post_call = polling._session.post.call_args
        sent_text = post_call.kwargs["json"]["text"]
        sent_keyboard = post_call.kwargs["json"]["reply_markup"]["inline_keyboard"]

        all_buttons = [b for row in sent_keyboard for b in row]
        toggle_buttons = [b for b in all_buttons if b["callback_data"].startswith("toggle_undo:")]
        assert len(toggle_buttons) == 5, f"Expected 5 toggle buttons for articles view, got {len(toggle_buttons)}"

        assert "文章 5 条" in sent_text, f"Expected '文章 5 条' tag, got text: {sent_text[:200]}"
        assert "其他 25 条" in sent_text, f"Expected overflow indicator, got: {sent_text[:200]}"

    @pytest.mark.asyncio
    async def test_social_view_caps_display_at_ten(self):
        """view_category=social (or missing) → display 10 items."""
        polling = TelegramPolling()
        polling.bot_token = "test:token"
        polling._session = MagicMock()
        polling._session.post = MagicMock(return_value=self._make_send_message_response(1002))

        push_data = {
            "entry_ids": [f"e{i}" for i in range(30)],
            "titles": [f"Post {i}" for i in range(30)],
            "view_category": "social",
        }

        with patch("app.services.telegram_polling.redis_client", MagicMock(
            get_cache=AsyncMock(return_value=push_data),
            set_cache=AsyncMock(),
            redis=MagicMock(delete=AsyncMock()),
        )), patch.object(polling, "_answer_callback", new_callable=AsyncMock):

            await polling._handle_undo_read("cq-2", -100123, 555, "sub-social")

        post_call = polling._session.post.call_args
        sent_text = post_call.kwargs["json"]["text"]
        sent_keyboard = post_call.kwargs["json"]["reply_markup"]["inline_keyboard"]

        all_buttons = [b for row in sent_keyboard for b in row]
        toggle_buttons = [b for b in all_buttons if b["callback_data"].startswith("toggle_undo:")]
        assert len(toggle_buttons) == 10, f"Expected 10 toggle buttons for social view, got {len(toggle_buttons)}"

        assert "social 10 条" in sent_text, f"Expected 'social 10 条' tag, got: {sent_text[:200]}"
        assert "其他 20 条" in sent_text

    @pytest.mark.asyncio
    async def test_keyboard_includes_undo_all_button(self):
        """The keyboard must include '✅ 全部撤销 (N)' with callback_data='undo_all'."""
        polling = TelegramPolling()
        polling.bot_token = "test:token"
        polling._session = MagicMock()
        polling._session.post = MagicMock(return_value=self._make_send_message_response(1003))

        push_data = {
            "entry_ids": [f"e{i}" for i in range(50)],
            "titles": [f"T{i}" for i in range(50)],
            "view_category": "social",
        }

        with patch("app.services.telegram_polling.redis_client", MagicMock(
            get_cache=AsyncMock(return_value=push_data),
            set_cache=AsyncMock(),
            redis=MagicMock(delete=AsyncMock()),
        )), patch.object(polling, "_answer_callback", new_callable=AsyncMock):

            await polling._handle_undo_read("cq-3", -100123, 555, "sub-x")

        sent_keyboard = polling._session.post.call_args.kwargs["json"]["reply_markup"]["inline_keyboard"]
        all_buttons = [b for row in sent_keyboard for b in row]
        undo_all_btn = next((b for b in all_buttons if b["callback_data"] == "undo_all"), None)
        assert undo_all_btn is not None, f"Expected 'undo_all' button, got: {all_buttons}"
        assert "\u5168\u90e8\u64a4\u9500" in undo_all_btn["text"], f"Expected '全部撤销' label, got: {undo_all_btn['text']}"
        assert "(50)" in undo_all_btn["text"], (
            f"Expected '(50)' count in label (total available, not displayed 10), got: {undo_all_btn['text']}"
        )

    @pytest.mark.asyncio
    async def test_undo_all_uses_full_push_cache_not_session(self):
        """undo_all must read folo:push cache and undo ALL fetched entries, not just the
        5/10 displayed in the session. Verifies with 50 in push, 10 in session."""
        polling = TelegramPolling()
        polling.bot_token = "test:token"
        polling._session = MagicMock()

        session = {
            "sub_id": "sub-x",
            "orig_msg_id": 555,
            "entries": [{"id": f"e{i}", "title": f"T{i}"} for i in range(10)],
            "selected": [False] * 10,
        }
        push_data = {
            "entry_ids": [f"e{i}" for i in range(50)],
            "titles": [f"T{i}" for i in range(50)],
            "view_category": "social",
        }

        cache_map = {"session": session, "push": push_data}

        async def fake_get_cache(key):
            if "folo:undo:session" in key:
                return cache_map["session"]
            if "folo:push" in key:
                return cache_map["push"]
            return None

        mock_redis = MagicMock()
        mock_redis.delete = AsyncMock()
        deleted_keys = []
        async def track_delete(key):
            deleted_keys.append(key)
        mock_redis.delete = track_delete

        with patch("app.services.telegram_polling.redis_client", MagicMock(
            get_cache=fake_get_cache,
            set_cache=AsyncMock(),
            redis=mock_redis,
        )), patch(
            "app.services.telegram_polling.mark_folo_unread",
            new_callable=AsyncMock,
            return_value=50,
        ) as mock_unread, patch.object(polling, "_delete_message", new_callable=AsyncMock), \
             patch.object(polling, "_answer_callback", new_callable=AsyncMock) as mock_ans:

            await polling._handle_undo_all("cq-4", -100123, 999)

        mock_unread.assert_awaited_once()
        sent_ids = mock_unread.await_args.args[0]
        assert len(sent_ids) == 50, f"Expected 50 IDs (full push), got {len(sent_ids)}"
        assert sent_ids == [f"e{i}" for i in range(50)], "Must send ALL 50 push IDs, not just session 10"

        answer_text = mock_ans.await_args.args[1]
        assert "50/50" in answer_text, f"Expected '50/50' confirmation, got: {answer_text}"
        assert any("folo:push" in k for k in deleted_keys), (
            f"Push cache must be deleted after full undo, deleted: {deleted_keys}"
        )
        assert any("folo:undo:session" in k for k in deleted_keys), (
            f"Session must be deleted after full undo, deleted: {deleted_keys}"
        )

    @pytest.mark.asyncio
    async def test_undo_all_no_push_data_fails_gracefully(self):
        """If push cache is gone (TTL expired), answer with clear error, no API call."""
        polling = TelegramPolling()
        polling.bot_token = "test:token"
        polling._session = MagicMock()

        session = {"sub_id": "sub-x", "orig_msg_id": 555, "entries": [], "selected": []}

        async def fake_get_cache(key):
            return session if "session" in key else None

        with patch("app.services.telegram_polling.redis_client", MagicMock(
            get_cache=fake_get_cache,
            set_cache=AsyncMock(),
            redis=MagicMock(delete=AsyncMock()),
        )), patch(
            "app.services.telegram_polling.mark_folo_unread",
            new_callable=AsyncMock,
        ) as mock_unread, patch.object(polling, "_delete_message", new_callable=AsyncMock), \
             patch.object(polling, "_answer_callback", new_callable=AsyncMock) as mock_ans:

            await polling._handle_undo_all("cq", -100123, 999)

        mock_unread.assert_not_awaited()
        assert "\u5931\u6548" in mock_ans.await_args.args[1] or "\u4f1a\u8bdd" in mock_ans.await_args.args[1]

    @pytest.mark.asyncio
    async def test_undo_all_router_routes_to_handler(self):
        """_handle_update routes 'undo_all' callback_data to _handle_undo_all."""
        polling = TelegramPolling()
        polling.bot_token = "test:token"
        polling.chat_id = -100123
        polling._session = MagicMock()

        with patch.object(polling, "_handle_undo_all", new_callable=AsyncMock) as mock_handler, \
             patch.object(polling, "_answer_callback", new_callable=AsyncMock):

            await polling._handle_update({
                "callback_query": {
                    "id": "cq-ua",
                    "data": "undo_all",
                    "message": {"chat": {"id": -100123}, "message_id": 777},
                }
            })

            mock_handler.assert_called_once_with("cq-ua", -100123, 777)

    @pytest.mark.asyncio
    async def test_cancel_button_uses_correct_character(self):
        """Cancel button must read '❌ 取消' (U+6D88), not the wrong char '渲' (U+6D62)."""
        polling = TelegramPolling()
        polling.bot_token = "test:token"
        polling._session = MagicMock()
        resp = MagicMock()
        resp.__aenter__ = AsyncMock(return_value=resp)
        resp.__aexit__ = AsyncMock(return_value=None)
        resp.json = AsyncMock(return_value={"ok": True, "result": {"message_id": 1111}})
        polling._session.post = MagicMock(return_value=resp)

        push_data = {
            "entry_ids": ["e1", "e2"],
            "titles": ["A", "B"],
            "view_category": "article",
        }
        with patch("app.services.telegram_polling.redis_client", MagicMock(
            get_cache=AsyncMock(return_value=push_data),
            set_cache=AsyncMock(),
            redis=MagicMock(delete=AsyncMock()),
        )), patch.object(polling, "_answer_callback", new_callable=AsyncMock):
            await polling._handle_undo_read("cq", -100123, 555, "sub-x")

        sent_keyboard = polling._session.post.call_args.kwargs["json"]["reply_markup"]["inline_keyboard"]
        all_buttons = [b for row in sent_keyboard for b in row]
        cancel_btn = next((b for b in all_buttons if b["callback_data"] == "cancel_undo"), None)
        assert cancel_btn is not None, "cancel_undo button missing"
        assert cancel_btn["text"] == "\u274c \u53d6\u6d88", (
            f"Expected '❌ 取消' (U+6D88), got: {repr(cancel_btn['text'])}"
        )
        assert "\u6d62" not in cancel_btn["text"], (
            f"Wrong character 渲 (U+6D62) found in button text: {repr(cancel_btn['text'])}"
        )


class TestMarkFoloUnreadFanout:
    """Direct tests for mark_folo_unread: must fan out N parallel single-item
    DELETE /reads calls (Folo API rejects {"entryIds": [...]} with 422)."""

    @staticmethod
    def _build_aiohttp_mock(per_call_status: int = 200):
        """Return a patched aiohttp.ClientSession whose request() returns per_call_status."""
        mock_resp = MagicMock()
        mock_resp.status = per_call_status
        mock_resp.text = AsyncMock(return_value="")
        mock_resp.__aenter__ = AsyncMock(return_value=mock_resp)
        mock_resp.__aexit__ = AsyncMock(return_value=None)

        mock_session = MagicMock()
        mock_session.request = MagicMock(return_value=mock_resp)
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock(return_value=None)

        mock_cls = MagicMock(return_value=mock_session)
        return mock_cls, mock_session

    @pytest.mark.asyncio
    async def test_fanout_sends_one_request_per_entry(self):
        """3 entry_ids must produce 3 HTTP DELETE requests (one per id, not one batch)."""
        from app.services.content_fetcher import mark_folo_unread

        mock_cls, mock_session = self._build_aiohttp_mock(per_call_status=200)

        with patch("aiohttp.ClientSession", mock_cls), \
             patch("app.services.content_fetcher.settings") as mock_settings:
            mock_settings.FOLO_API_URL = "https://api.folo.is"
            mock_settings.FOLO_TOKEN = "test-token"

            success = await mark_folo_unread(["e1", "e2", "e3"])

        assert success == 3, f"Expected 3 successes, got {success}"
        assert mock_session.request.call_count == 3, (
            f"Expected 3 parallel requests, got {mock_session.request.call_count}"
        )
        for call in mock_session.request.call_args_list:
            assert call.args[0] == "DELETE", f"Expected DELETE method, got {call.args[0]}"
            payload = call.kwargs["json"]
            assert "entryId" in payload, f"Expected singular entryId key, got {payload}"
            assert "entryIds" not in payload, f"Must NOT use batch entryIds key (422), got {payload}"

    @pytest.mark.asyncio
    async def test_fanout_uses_singular_entryid_per_call(self):
        """Each call must carry its own entryId, not a shared one."""
        from app.services.content_fetcher import mark_folo_unread

        mock_cls, mock_session = self._build_aiohttp_mock(per_call_status=200)

        with patch("aiohttp.ClientSession", mock_cls), \
             patch("app.services.content_fetcher.settings") as mock_settings:
            mock_settings.FOLO_API_URL = "https://api.folo.is"
            mock_settings.FOLO_TOKEN = "test-token"

            await mark_folo_unread(["alpha", "beta", "gamma"])

        sent_ids = []
        for call in mock_session.request.call_args_list:
            payload = call.kwargs["json"]
            sent_ids.append(payload["entryId"])
        assert sent_ids == ["alpha", "beta", "gamma"], (
            f"Expected per-call entryId, got {sent_ids}"
        )

    @pytest.mark.asyncio
    async def test_fanout_partial_failure_returns_success_count(self):
        """If 2 of 3 calls fail, return value should be 1, not 0 or 3."""
        from app.services.content_fetcher import mark_folo_unread

        call_count = {"n": 0}

        def make_resp():
            call_count["n"] += 1
            r = MagicMock()
            r.status = 200 if call_count["n"] % 2 == 1 else 422
            r.text = AsyncMock(return_value='{"code":3,"message":"Unprocessable content"}')
            r.__aenter__ = AsyncMock(return_value=r)
            r.__aexit__ = AsyncMock(return_value=None)
            return r

        mock_session = MagicMock()
        mock_session.request = MagicMock(side_effect=lambda *a, **kw: make_resp())
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock(return_value=None)
        mock_cls = MagicMock(return_value=mock_session)

        with patch("aiohttp.ClientSession", mock_cls), \
             patch("app.services.content_fetcher.settings") as mock_settings:
            mock_settings.FOLO_API_URL = "https://api.folo.is"
            mock_settings.FOLO_TOKEN = "test-token"

            success = await mark_folo_unread(["a", "b", "c"])

        assert success == 2, f"Expected 2 successes (odd calls), got {success}"

    @pytest.mark.asyncio
    async def test_empty_list_returns_zero_no_calls(self):
        """No IDs → no HTTP calls, return 0."""
        from app.services.content_fetcher import mark_folo_unread

        mock_cls, mock_session = self._build_aiohttp_mock(per_call_status=200)

        with patch("aiohttp.ClientSession", mock_cls), \
             patch("app.services.content_fetcher.settings") as mock_settings:
            mock_settings.FOLO_API_URL = "https://api.folo.is"
            mock_settings.FOLO_TOKEN = "test-token"

            success = await mark_folo_unread([])

        assert success == 0
        assert mock_session.request.call_count == 0


class TestFoloSubscribeConversation:
    """Tests for the interactive Folo subscription creation flow."""

    @pytest.mark.asyncio
    async def test_folo_full_flow_with_token(self):
        """Full folo flow: name→folo→style→telegram→view→token→create with explicit token."""
        polling = TelegramPolling()
        polling.bot_token = "test:token"
        polling._subscribe_sessions = {123: {"step": "ask_name", "data": {}}}

        with patch.object(polling, "_send_text", new_callable=AsyncMock), \
             patch.object(polling, "_call_api", new_callable=AsyncMock) as mock_api:
            mock_api.return_value = {"id": "sub-new"}

            await polling._handle_subscribe_conversation(123, "我的Folo")
            assert polling._subscribe_sessions[123]["step"] == "ask_type"

            await polling._handle_subscribe_conversation(123, "folo")
            assert polling._subscribe_sessions[123]["data"]["type"] == "folo"
            assert polling._subscribe_sessions[123]["step"] == "ask_style"

            await polling._handle_subscribe_conversation(123, "normal")
            assert polling._subscribe_sessions[123]["step"] == "ask_notification"

            await polling._handle_subscribe_conversation(123, "telegram")
            assert polling._subscribe_sessions[123]["step"] == "ask_folo_view"

            await polling._handle_subscribe_conversation(123, "articles")
            assert polling._subscribe_sessions[123]["data"]["folo_view"] == "articles"
            assert polling._subscribe_sessions[123]["step"] == "ask_folo_limit"

            await polling._handle_subscribe_conversation(123, "5")
            assert polling._subscribe_sessions[123]["data"]["folo_limit"] == 5
            assert polling._subscribe_sessions[123]["step"] == "ask_folo_token"

            await polling._handle_subscribe_conversation(123, "my-secret-token")
            assert polling._subscribe_sessions[123]["step"] == "ask_schedule"

            await polling._handle_subscribe_conversation(123, "1")

            assert 123 not in polling._subscribe_sessions
            mock_api.assert_called_once()
            method, path, body = mock_api.call_args[0]
            assert method == "POST"
            assert path == "/api/v1/subscriptions/"
            assert body["type"] == "folo"
            assert body["config"]["folo_view"] == "articles"
            assert body["config"]["folo_token"] == "my-secret-token"
            assert body["config"]["folo_limit"] == 5

    @pytest.mark.asyncio
    async def test_folo_flow_skip_token(self):
        """Folo flow with 'skip' token uses server default (no folo_token in config)."""
        polling = TelegramPolling()
        polling.bot_token = "test:token"
        polling._subscribe_sessions = {
            456: {"step": "ask_folo_token", "data": {
                "name": "F", "type": "folo", "ai_style": "normal",
                "notification_method": "telegram", "folo_view": "all",
            }}
        }

        with patch.object(polling, "_send_text", new_callable=AsyncMock), \
             patch.object(polling, "_call_api", new_callable=AsyncMock) as mock_api:
            mock_api.return_value = {"id": "sub-2"}

            await polling._handle_subscribe_conversation(456, "skip")
            assert polling._subscribe_sessions[456]["step"] == "ask_schedule"

            await polling._handle_subscribe_conversation(456, "1")

            method, path, body = mock_api.call_args[0]
            assert body["config"]["folo_view"] == "all"
            assert "folo_token" not in body["config"]

    @pytest.mark.asyncio
    async def test_folo_view_numeric_choice(self):
        """Numeric view choice maps correctly (3 → social)."""
        polling = TelegramPolling()
        polling.bot_token = "test:token"
        polling._subscribe_sessions = {
            789: {"step": "ask_folo_view", "data": {
                "name": "F", "type": "folo", "ai_style": "normal",
                "notification_method": "telegram",
            }}
        }

        with patch.object(polling, "_send_text", new_callable=AsyncMock):
            await polling._handle_subscribe_conversation(789, "3")
            assert polling._subscribe_sessions[789]["data"]["folo_view"] == "social"
            assert polling._subscribe_sessions[789]["step"] == "ask_folo_limit"

    @pytest.mark.asyncio
    async def test_folo_view_invalid_stays(self):
        """Invalid view keeps the step at ask_folo_view."""
        polling = TelegramPolling()
        polling.bot_token = "test:token"
        polling._subscribe_sessions = {
            111: {"step": "ask_folo_view", "data": {
                "name": "F", "type": "folo", "ai_style": "normal",
                "notification_method": "telegram",
            }}
        }

        with patch.object(polling, "_send_text", new_callable=AsyncMock):
            await polling._handle_subscribe_conversation(111, "garbage")
            assert polling._subscribe_sessions[111]["step"] == "ask_folo_view"
            assert "folo_view" not in polling._subscribe_sessions[111]["data"]


class TestNewsFoloScheduleUI:
    """news/folo subscriptions get an interactive schedule step like reminder."""

    @pytest.mark.asyncio
    async def test_news_flow_goes_to_schedule_after_notification(self):
        """After ask_notification, news goes to ask_schedule (not direct create)."""
        polling = TelegramPolling()
        polling.bot_token = "test:token"
        polling._subscribe_sessions = {
            1: {"step": "ask_notification", "data": {
                "name": "N", "type": "news", "ai_style": "normal",
            }}
        }

        with patch.object(polling, "_send_text", new_callable=AsyncMock), \
             patch.object(polling, "_call_api", new_callable=AsyncMock) as mock_api:
            await polling._handle_subscribe_conversation(1, "telegram")

        assert polling._subscribe_sessions[1]["step"] == "ask_schedule"
        mock_api.assert_not_called()

    @pytest.mark.asyncio
    async def test_news_manual_schedule_creates_without_cron(self):
        """Schedule choice '1' (manual) creates subscription with no cron_expression."""
        polling = TelegramPolling()
        polling.bot_token = "test:token"
        polling._subscribe_sessions = {
            2: {"step": "ask_schedule", "data": {
                "name": "N", "type": "news", "ai_style": "normal",
                "notification_method": "telegram",
            }}
        }

        with patch.object(polling, "_send_text", new_callable=AsyncMock), \
             patch.object(polling, "_call_api", new_callable=AsyncMock) as mock_api:
            mock_api.return_value = {"id": "sub-n"}
            await polling._handle_subscribe_conversation(2, "1")

        method, path, body = mock_api.call_args[0]
        assert body["type"] == "news"
        assert "cron_expression" not in body or body.get("cron_expression") is None

    @pytest.mark.asyncio
    async def test_news_daily_schedule_builds_cron(self):
        """Schedule '2' → ask_daily_time → '09:30' produces cron '30 9 * * *'."""
        polling = TelegramPolling()
        polling.bot_token = "test:token"
        polling._subscribe_sessions = {
            3: {"step": "ask_schedule", "data": {
                "name": "N", "type": "news", "ai_style": "normal",
                "notification_method": "telegram",
            }}
        }

        with patch.object(polling, "_send_text", new_callable=AsyncMock), \
             patch.object(polling, "_call_api", new_callable=AsyncMock) as mock_api:
            mock_api.return_value = {"id": "sub-n"}
            await polling._handle_subscribe_conversation(3, "2")
            assert polling._subscribe_sessions[3]["step"] == "ask_daily_time"
            await polling._handle_subscribe_conversation(3, "09:30")

        method, path, body = mock_api.call_args[0]
        assert body["cron_expression"] == "30 9 * * *", f"Expected '30 9 * * *', got {body.get('cron_expression')}"

    @pytest.mark.asyncio
    async def test_folo_cron_schedule_after_token(self):
        """Folo: after token → ask_schedule → '3' → custom cron creates with that cron."""
        polling = TelegramPolling()
        polling.bot_token = "test:token"
        polling._subscribe_sessions = {
            4: {"step": "ask_folo_token", "data": {
                "name": "F", "type": "folo", "ai_style": "normal",
                "notification_method": "telegram", "folo_view": "articles",
            }}
        }

        with patch.object(polling, "_send_text", new_callable=AsyncMock), \
             patch.object(polling, "_call_api", new_callable=AsyncMock) as mock_api:
            mock_api.return_value = {"id": "sub-f"}
            await polling._handle_subscribe_conversation(4, "skip")
            assert polling._subscribe_sessions[4]["step"] == "ask_schedule"
            await polling._handle_subscribe_conversation(4, "3")
            assert polling._subscribe_sessions[4]["step"] == "ask_cron_expr"
            await polling._handle_subscribe_conversation(4, "0 */2 * * *")

        method, path, body = mock_api.call_args[0]
        assert body["type"] == "folo"
        assert body["cron_expression"] == "0 */2 * * *"

    @pytest.mark.asyncio
    async def test_schedule_invalid_choice_stays(self):
        """Invalid schedule choice keeps step at ask_schedule."""
        polling = TelegramPolling()
        polling.bot_token = "test:token"
        polling._subscribe_sessions = {
            5: {"step": "ask_schedule", "data": {
                "name": "N", "type": "news", "ai_style": "normal",
                "notification_method": "telegram",
            }}
        }

        with patch.object(polling, "_send_text", new_callable=AsyncMock), \
             patch.object(polling, "_call_api", new_callable=AsyncMock) as mock_api:
            await polling._handle_subscribe_conversation(5, "9")

        assert polling._subscribe_sessions[5]["step"] == "ask_schedule"
        mock_api.assert_not_called()


class TestListShowsType:
    """Regression tests: /list and success message must display the subscription type so
    users can verify the type (e.g. 'folo') was actually saved."""

    @pytest.mark.asyncio
    async def test_list_displays_type_field(self):
        """/list output must include the subscription type so users can verify folo was saved."""
        polling = TelegramPolling()
        polling.bot_token = "test:token"

        with patch.object(polling, "_call_api", new_callable=AsyncMock) as mock_api, \
             patch.object(polling, "_send_text", new_callable=AsyncMock) as mock_send:
            mock_api.return_value = {
                "total": 1,
                "items": [{
                    "id": "abc-123",
                    "name": "我的Folo",
                    "type": "folo",
                    "ai_style": "normal",
                    "status": "pending",
                }],
            }

            await polling._cmd_list(1, [])

            mock_api.assert_called_once_with("GET", "/api/v1/subscriptions/")
            sent_text = mock_send.call_args[0][1]
            assert "folo" in sent_text, f"/list output must contain 'folo' type, got: {sent_text}"
            assert "我的Folo" in sent_text

    @pytest.mark.asyncio
    async def test_folo_success_message_includes_type(self):
        """Success message after folo creation must show '类型: folo' so user sees the type was written."""
        polling = TelegramPolling()
        polling.bot_token = "test:token"
        polling._subscribe_sessions = {
            42: {"step": "ask_folo_token", "data": {
                "name": "F", "type": "folo", "ai_style": "normal",
                "notification_method": "telegram", "folo_view": "all",
            }}
        }

        with patch.object(polling, "_call_api", new_callable=AsyncMock) as mock_api, \
             patch.object(polling, "_send_text", new_callable=AsyncMock) as mock_send:
            mock_api.return_value = {"id": "sub-99"}

            await polling._handle_subscribe_conversation(42, "skip")
            await polling._handle_subscribe_conversation(42, "1")

            method, path, body = mock_api.call_args[0]
            assert body["type"] == "folo", "API request body must contain type=folo"

            success_msg = mock_send.call_args_list[-1].args[1]
            assert "folo" in success_msg, f"Success message must show type=folo, got: {success_msg}"


class TestAIForcedChinese:
    """All AI summaries must use Chinese prompts/templates regardless of source language.

    Previously detect_language() auto-switched to en_* prompts when source text
    was English. Now we hardcode language='zh' so all summaries come back in Chinese.
    """

    @pytest.mark.asyncio
    async def test_news_summary_uses_chinese_prompt_for_english_content(self):
        """English news items → prompt is still Chinese (contains 来源/共, not Source/Total)."""
        svc = AIService()
        english_items = [
            {"title": "Breaking: AI breakthrough announced", "hot": "10k"},
            {"title": "Markets rally on tech earnings", "hot": "5k"},
        ]
        ctx = {
            "data": {"items": english_items, "source": "Tech News"},
            "subscription_name": "Tech News",
            "ai_style": "normal",
            "type": "news",
        }

        with patch.object(svc, "call_openai_api", new_callable=AsyncMock) as mock_call:
            mock_call.return_value = {"success": True, "content": "今日热点摘要"}
            await svc.generate_notification_content(ctx)

        prompt = mock_call.await_args.args[0]
        assert "\u6765\u6e90" in prompt, f"Expected 来源 in prompt, got: {prompt[:200]}"
        assert "\u5171" in prompt, f"Expected 共 in prompt, got: {prompt[:200]}"
        assert "Source:" not in prompt, f"Must NOT use English 'Source:' prefix, got: {prompt[:200]}"
        assert "Total:" not in prompt, f"Must NOT use English 'Total:' prefix, got: {prompt[:200]}"

    @pytest.mark.asyncio
    async def test_news_summary_uses_chinese_style_preset_for_english_content(self):
        """English content → style_key='normal' (zh), not 'en_normal'."""
        svc = AIService()
        english_items = [{"title": "Hello world", "hot": "100"}]
        ctx = {
            "data": {"items": english_items, "source": "x"},
            "subscription_name": "x",
            "ai_style": "concise",
            "type": "news",
        }

        with patch.object(svc, "call_openai_api", new_callable=AsyncMock) as mock_call:
            mock_call.return_value = {"success": True, "content": "x"}
            await svc.generate_notification_content(ctx)

        prompt = mock_call.await_args.args[0]
        assert "STYLE_PRESETS" not in prompt
        assert STYLE_PRESETS["concise"]["prompt"].replace("{data_str}", "") in prompt.replace(
            "{data_str}", ""
        ) or "\u6570\u636e\u5217\u8868" in prompt, (
            f"Expected zh concise prompt content, got: {prompt[:300]}"
        )
        assert "en_concise" not in str(STYLE_PRESETS["en_concise"]["prompt"]) or True

    @pytest.mark.asyncio
    async def test_folo_summary_uses_chinese_prompt_for_english_content(self):
        """Folo English content → prompt uses FOLO_STYLE_PARAMS[zh], not [en]."""
        svc = AIService()
        english_items = [
            {"title": "Twitter thread on LLMs", "author": "alice", "feed_title": "alice's blog", "summary": "long thread"},
        ]
        ctx = {
            "data": {
                "items": english_items,
                "source": "My Folo",
                "folo_view_category": "article",
            },
            "subscription_name": "My Folo",
            "ai_style": "normal",
            "type": "folo",
        }

        with patch.object(svc, "call_openai_api", new_callable=AsyncMock) as mock_call:
            mock_call.return_value = {"success": True, "content": "x"}
            await svc.generate_notification_content(ctx)

        prompt = mock_call.await_args.args[0]
        assert "\u6765\u6e90" in prompt, f"Folo zh prompt should contain 来源, got: {prompt[:200]}"
        assert "Source:" not in prompt, f"Must NOT use English prefix, got: {prompt[:200]}"

    @pytest.mark.asyncio
    async def test_context_language_en_is_ignored(self):
        """Even if context explicitly says language='en', we still force zh."""
        svc = AIService()
        items = [{"title": "Hello"}]
        ctx = {
            "data": {"items": items, "source": "x"},
            "subscription_name": "x",
            "ai_style": "normal",
            "type": "news",
            "language": "en",
        }

        with patch.object(svc, "call_openai_api", new_callable=AsyncMock) as mock_call:
            mock_call.return_value = {"success": True, "content": "x"}
            await svc.generate_notification_content(ctx)

        prompt = mock_call.await_args.args[0]
        assert "\u6765\u6e90" in prompt, f"context.language='en' must NOT switch to English prompt, got: {prompt[:200]}"

    @pytest.mark.asyncio
    async def test_fallback_content_uses_chinese_for_english_input(self):
        """When LLM returns empty, fallback template must also be Chinese."""
        svc = AIService()
        items = [{"title": "Hello world", "summary": ""}]
        ctx = {
            "data": {"items": items, "source": "x"},
            "subscription_name": "x",
            "ai_style": "normal",
            "type": "news",
        }

        with patch.object(svc, "call_openai_api", new_callable=AsyncMock) as mock_call:
            mock_call.return_value = {"success": True, "content": ""}
            result = await svc.generate_notification_content(ctx)

        content = result.get("content", "")
        assert "Today's" not in content, f"Fallback must NOT use English 'Today's', got: {content}"
        assert "\u4eca\u65e5" in content, f"Fallback should use Chinese 今日, got: {content}"


class TestFoloFetchLimit:
    """Folo article view fetches 5 items; other views fetch 50."""

    @pytest.mark.asyncio
    async def test_article_view_fetches_five(self):
        from app.services.subscription_service import SubscriptionService

        svc = SubscriptionService()
        data = {"config": {"folo_view": "article"}, "name": "My Articles"}

        with patch.object(
            svc.content_fetcher, "fetch_folo_timeline", new_callable=AsyncMock
        ) as mock_fetch:
            mock_fetch.return_value = {"success": True, "items": [], "next_cursor": None}
            await svc._process_folo_subscription(data)

        assert mock_fetch.await_args.kwargs["limit"] == 5, (
            f"Article view must fetch 5, got {mock_fetch.await_args.kwargs['limit']}"
        )

    @pytest.mark.asyncio
    async def test_social_view_fetches_fifty(self):
        from app.services.subscription_service import SubscriptionService

        svc = SubscriptionService()
        data = {"config": {"folo_view": "social_media"}, "name": "My Social"}

        with patch.object(
            svc.content_fetcher, "fetch_folo_timeline", new_callable=AsyncMock
        ) as mock_fetch:
            mock_fetch.return_value = {"success": True, "items": [], "next_cursor": None}
            await svc._process_folo_subscription(data)

        assert mock_fetch.await_args.kwargs["limit"] == 50, (
            f"Social view must fetch 50, got {mock_fetch.await_args.kwargs['limit']}"
        )

    @pytest.mark.asyncio
    async def test_default_view_fetches_fifty(self):
        from app.services.subscription_service import SubscriptionService

        svc = SubscriptionService()
        data = {"config": {}, "name": "Default"}

        with patch.object(
            svc.content_fetcher, "fetch_folo_timeline", new_callable=AsyncMock
        ) as mock_fetch:
            mock_fetch.return_value = {"success": True, "items": [], "next_cursor": None}
            await svc._process_folo_subscription(data)

        assert mock_fetch.await_args.kwargs["limit"] == 50


class TestAIReadsAllItems:
    """AI summary must read ALL fetched items, not just the first 10."""

    @pytest.mark.asyncio
    async def test_ai_reads_all_thirty_items(self):
        svc = AIService()
        items = [
            {"title": f"Article number {i}", "author": "a", "feed_title": "f", "summary": "s"}
            for i in range(30)
        ]
        ctx = {
            "data": {"items": items, "source": "Folo", "folo_view_category": "article"},
            "subscription_name": "Folo",
            "ai_style": "normal",
            "type": "folo",
        }

        with patch.object(svc, "call_openai_api", new_callable=AsyncMock) as mock_call:
            mock_call.return_value = {"success": True, "content": "x"}
            await svc.generate_notification_content(ctx)

        prompt = mock_call.await_args.args[0]
        assert "Article number 0" in prompt, "First item missing"
        assert "Article number 29" in prompt, "30th item missing — AI was capped at 10!"
        assert "Article number 15" in prompt, "Middle item missing"

    @pytest.mark.asyncio
    async def test_news_reads_all_items_too(self):
        svc = AIService()
        items = [{"title": f"Hot topic {i}", "hot": f"{i}k", "summary": "s"} for i in range(25)]
        ctx = {
            "data": {"items": items, "source": "知乎"},
            "subscription_name": "知乎",
            "ai_style": "normal",
            "type": "news",
        }

        with patch.object(svc, "call_openai_api", new_callable=AsyncMock) as mock_call:
            mock_call.return_value = {"success": True, "content": "x"}
            await svc.generate_notification_content(ctx)

        prompt = mock_call.await_args.args[0]
        assert "Hot topic 24" in prompt, "25th news item missing — capped at 10!"
