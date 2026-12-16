"""Phase 0 regression & security hardening tests."""

from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.rate_limiter import RateLimitMiddleware
from app.core.scheduler import Scheduler
from app.core.url_security import (
    UnsafeURLError,
    is_local_url,
    redact_url,
    validate_http_url,
    validate_public_http_url,
)
from app.main import app
from app.services.ai_service import AIService
from app.services.audio_transcription import AudioTranscriptionError, AudioTranscriptionService
from app.services.content_fetcher import _parse_rss_xml, fetch_rss_feed
from app.services.notification_service import (
    NotificationService,
    _build_audio_message_text,
    _build_failure_message_text,
    _build_folo_message_text,
)
from app.services.telegram_polling import TelegramPolling


class TestFailureNotificationAndHtmlEscape:
    @pytest.mark.asyncio
    async def test_failure_alert_sends_failure_text_not_no_data(self):
        svc = NotificationService()
        failure_html = _build_failure_message_text(
            source="RSS <Tech & AI>",
            sub_type="rss",
            failure_reason="max_retries_exceeded",
            error_detail="HTTP 500 <bad>",
            retry_count=3,
            timestamp="2026-12-12 10:00:00",
        )
        assert "2026-12-12 10:00:00" in failure_html
        assert "RSS &lt;Tech &amp; AI&gt;" in failure_html
        assert "HTTP 500 &lt;bad&gt;" in failure_html

        payload = {
            "subscription_id": "sub-fail-1",
            "type": "telegram",
            "subscription_type": "rss",
            "ai_style": "normal",
            "data": {
                "source": "RSS <Tech & AI>",
                "total": 0,
                "items": [],
                "summary": "",
                "ai_summary": failure_html,
                "skip_ai": True,
                "is_failure_notification": True,
            },
        }

        with patch.object(settings, "TELEGRAM_BOT_TOKEN", "bot:tok"), \
             patch.object(settings, "TELEGRAM_CHAT_ID", "12345"), \
             patch.object(svc, "_call_telegram_api", new_callable=AsyncMock, return_value={"success": True, "message_id": 99}) as mock_tg, \
             patch.object(svc, "_save_history", new_callable=AsyncMock) as mock_hist:
            res = await svc.send_notification(payload)

        assert res["success"] is True
        sent_text = mock_tg.await_args.args[0]["text"]
        assert "订阅处理失败" in sent_text
        assert sent_text != "暂无数据"
        mock_hist.assert_not_awaited()

    def test_telegram_message_builders_escape_html(self):
        folo_txt = _build_folo_message_text("A <B> & C", 2, "x < y & z > 0", "https://telegra.ph/p?a=1&b=2")
        assert "<b>A &lt;B&gt; &amp; C</b>" in folo_txt
        assert "x &lt; y &amp; z &gt; 0" in folo_txt
        assert 'href="https://telegra.ph/p?a=1&amp;b=2"' in folo_txt

        audio_txt = _build_audio_message_text("Pod <1>", "A & B <tag>", "https://telegra.ph/a")
        assert "<b>Pod &lt;1&gt;</b>" in audio_txt
        assert "A &amp; B &lt;tag&gt;" in audio_txt


class TestSchedulerNotificationRouting:
    @pytest.mark.asyncio
    async def test_webhook_subscription_enqueues_webhook_notification(self):
        sched = Scheduler()
        sub = {
            "id": "sub-wh-1",
            "name": "Webhook Test",
            "type": "reminder",
            "notification_method": "webhook",
            "webhook_url": "https://example.com/hook",
            "ai_style": "normal",
            "config": {"message": "Ping"},
        }
        with patch("app.core.scheduler.redis_client.get_retry_count", new_callable=AsyncMock, return_value=0), \
             patch("app.core.scheduler.redis_client.clear_retry_count", new_callable=AsyncMock), \
             patch("app.core.scheduler.redis_client.set_subscription_status", new_callable=AsyncMock), \
             patch("app.core.scheduler.redis_client.enqueue_notification", new_callable=AsyncMock) as mock_enq, \
             patch.object(
                 sched.subscription_service,
                 "process_subscription",
                 new_callable=AsyncMock,
                 return_value={"success": True, "needs_notification": True, "data": {"reminder_message": "Ping", "items": [{"title": "Ping"}]}},
             ):
            await sched.process_subscription(sub)

        enqueued = mock_enq.await_args.args[0]
        assert enqueued["type"] == "webhook"
        assert enqueued["webhook_url"] == "https://example.com/hook"

    @pytest.mark.asyncio
    async def test_legacy_webhook_default_without_url_falls_back_to_telegram(self):
        sched = Scheduler()
        sub = {
            "id": "sub-legacy-1",
            "name": "Legacy Sub",
            "type": "reminder",
            "notification_method": "webhook",
            "webhook_url": None,
            "ai_style": "normal",
            "config": {"message": "Ping"},
        }
        with patch.object(settings, "DEFAULT_WEBHOOK_URL", None), \
             patch("app.core.scheduler.redis_client.get_retry_count", new_callable=AsyncMock, return_value=0), \
             patch("app.core.scheduler.redis_client.clear_retry_count", new_callable=AsyncMock), \
             patch("app.core.scheduler.redis_client.set_subscription_status", new_callable=AsyncMock), \
             patch("app.core.scheduler.redis_client.enqueue_notification", new_callable=AsyncMock) as mock_enq, \
             patch.object(
                 sched.subscription_service,
                 "process_subscription",
                 new_callable=AsyncMock,
                 return_value={"success": True, "needs_notification": True, "data": {"reminder_message": "Ping", "items": [{"title": "Ping"}]}},
             ):
            await sched.process_subscription(sub)

        enqueued = mock_enq.await_args.args[0]
        assert enqueued["type"] == "telegram"


class TestSubscriptionUpdateCronSyncAndRssLinks:
    def test_put_subscription_syncs_cron_hash(self):
        client = TestClient(app)
        headers = {settings.API_KEY_HEADER: settings.API_KEYS[0]} if settings.API_KEYS else {}
        existing = {
            "id": "sub-cron-1",
            "name": "Old Name",
            "type": "rss",
            "status": "active",
            "config": {"feed_url": "https://example.com/rss"},
            "webhook_url": None,
            "notification_method": "telegram",
            "cron_expression": "0 8 * * *",
            "ai_style": "normal",
            "created_at": "2026-01-01T00:00:00",
            "updated_at": "2026-01-01T00:00:00",
            "max_retries": 3,
            "metadata": {},
            "tags": [],
        }

        with patch("app.api.subscriptions.redis_client.get_subscription_data", new_callable=AsyncMock, return_value=existing), \
             patch("app.api.subscriptions.redis_client.save_subscription_data", new_callable=AsyncMock), \
             patch("app.api.subscriptions.redis_client.clear_cache_pattern", new_callable=AsyncMock), \
             patch("app.api.subscriptions.redis_client.save_cron_subscription", new_callable=AsyncMock) as mock_save_cron, \
             patch("app.api.subscriptions.redis_client.remove_cron_subscription", new_callable=AsyncMock) as mock_rm_cron:
            resp = client.put(
                "/api/v1/subscriptions/sub-cron-1",
                json={"cron_expression": "0 9 * * *", "ai_style": "concise"},
                headers=headers,
            )
            assert resp.status_code == 200
            mock_save_cron.assert_awaited_once()
            assert mock_save_cron.await_args.args[1] == "0 9 * * *"
            assert mock_save_cron.await_args.args[2]["ai_style"] == "concise"
            assert mock_save_cron.await_args.args[2]["notification_method"] == "telegram"
            mock_rm_cron.assert_not_awaited()

    def test_rss_items_include_url_and_render_links_on_telegraph(self):
        xml = b"""<?xml version="1.0"?><rss version="2.0"><channel><title>F</title>
        <item><title>Post</title><link>https://example.com/p1</link><description>Hi</description></item>
        </channel></rss>"""
        parsed = _parse_rss_xml(xml, 5)
        item = parsed["items"][0]
        assert item["link"] == "https://example.com/p1"
        assert item["url"] == "https://example.com/p1"

        svc = NotificationService()
        # Even legacy RSS items containing only "link" must render clickable href
        nodes = svc._build_content_item_nodes(
            [{"title": "Legacy RSS", "link": "https://example.com/legacy", "summary": "Body"}],
            is_folo=False,
        )
        hrefs = [
            child["attrs"]["href"]
            for node in nodes
            for child in node.get("children", [])
            if isinstance(child, dict) and child.get("tag") == "a"
        ]
        assert "https://example.com/legacy" in hrefs


class TestAiSmartReplyAndRateLimiterAndTelegraphCache:
    @pytest.mark.asyncio
    async def test_generate_smart_reply_no_name_error(self):
        svc = AIService()
        with patch.object(svc, "call_openai_api", new_callable=AsyncMock, return_value={"success": True, "content": "已收到！"}) as mock_call:
            res = await svc.generate_smart_reply({"type": "test", "data": {"ok": True}})
        assert res == {"success": True, "reply": "已收到！"}
        assert "不超过50字" in mock_call.await_args.args[0]

    def test_rate_limiter_returns_429_json_response(self):
        mini = FastAPI()
        mini.add_middleware(RateLimitMiddleware, max_requests=2, window_seconds=60)

        @mini.get("/api/v1/ping")
        async def ping():
            return {"ok": True}

        tc = TestClient(mini)
        assert tc.get("/api/v1/ping").status_code == 200
        assert tc.get("/api/v1/ping").status_code == 200
        r3 = tc.get("/api/v1/ping")
        assert r3.status_code == 429
        assert "detail" in r3.json()

    @pytest.mark.asyncio
    async def test_telegraph_token_cached_across_calls(self):
        svc = NotificationService()
        mock_resp = MagicMock()
        mock_resp.json.return_value = {"ok": True, "result": {"access_token": "tok-abc"}}
        mock_client = MagicMock()
        mock_client.post = AsyncMock(return_value=mock_resp)

        with patch.object(settings, "TELEGRAPH_ACCESS_TOKEN", ""), \
             patch("app.services.notification_service.redis_client.redis", None):
            t1 = await svc._get_telegraph_token(mock_client)
            t2 = await svc._get_telegraph_token(mock_client)

        assert t1 == "tok-abc"
        assert t2 == "tok-abc"
        mock_client.post.assert_awaited_once()


class TestUrlSecurityAndAuthGuards:
    def test_url_helpers(self):
        assert is_local_url("http://localhost:8000/api/v1/subscriptions/") is True
        assert is_local_url("http://127.0.0.1:8000/test") is True
        assert is_local_url("https://api.telegram.org/bot") is False
        assert redact_url("https://user:pass@example.com/feed?token=secret#frag") == "https://example.com/feed"

    @pytest.mark.asyncio
    async def test_ssrf_blocks_private_and_loopback_urls(self):
        for bad in (
            "http://127.0.0.1:6379/",
            "http://localhost:8000/admin",
            "http://10.0.0.1/internal",
            "http://169.254.169.254/latest/meta-data/",
            "file:///etc/passwd",
            "https://user:pass@example.com/hook",
        ):
            with pytest.raises(UnsafeURLError):
                await validate_public_http_url(bad)

        # Explicitly allowlisted self-hosted host is permitted
        ok = await validate_public_http_url(
            "http://127.0.0.1:1200/v2ex/latest",
            allow_private_hosts={"127.0.0.1"},
        )
        assert ok == "http://127.0.0.1:1200/v2ex/latest"

    @pytest.mark.asyncio
    async def test_fetch_rss_webhook_and_audio_reject_ssrf(self):
        rss_res = await fetch_rss_feed("http://127.0.0.1:6379/feed.xml")
        assert rss_res["success"] is False
        assert "不安全" in rss_res["error"]

        notifier = NotificationService()
        wh_res = await notifier._send_webhook_notification(
            {"subscription_id": "s1", "webhook_url": "http://169.254.169.254/latest/meta-data/"}
        )
        assert wh_res["success"] is False
        assert "不安全" in wh_res["error"]

        audio = AudioTranscriptionService()
        with pytest.raises(AudioTranscriptionError, match="Blocked unsafe audio URL"):
            await audio.download_audio("http://127.0.0.1/secret.mp3")

    @pytest.mark.asyncio
    async def test_telegram_polling_rejects_unauthorized_chat_and_skips_proxy_for_local_api(self):
        tp = TelegramPolling()
        tp.chat_id = "11111"
        with patch.object(settings, "TELEGRAM_ALLOWED_CHAT_IDS", ["22222"]), \
             patch.object(tp, "_handle_command", new_callable=AsyncMock) as mock_cmd:
            await tp._handle_update({"message": {"chat": {"id": 99999}, "text": "/list"}})
            mock_cmd.assert_not_awaited()

            await tp._handle_update({"message": {"chat": {"id": 22222}, "text": "/list"}})
            mock_cmd.assert_awaited_once_with(22222, "/list")

        # Verify _call_api passes proxy=None for localhost API_BASE_URL
        fake_resp = MagicMock()
        fake_resp.text = AsyncMock(return_value='{"ok": true}')
        fake_ctx = AsyncMock()
        fake_ctx.__aenter__ = AsyncMock(return_value=fake_resp)
        fake_ctx.__aexit__ = AsyncMock(return_value=False)
        tp._session = MagicMock()
        tp._session.request = MagicMock(return_value=fake_ctx)

        with patch.object(settings, "API_BASE_URL", "http://localhost:8000"), \
             patch.object(settings, "PROXY_URL", "http://127.0.0.1:7890"):
            res = await tp._call_api("GET", "/api/v1/health/")
        assert res == {"ok": True}
        assert tp._session.request.call_args.kwargs["proxy"] is None

    def test_rag_and_history_endpoints_enforce_api_key(self):
        tc = TestClient(app)
        with patch.object(settings, "API_KEYS", ["secret-key-1"]):
            assert tc.get("/api/v1/rag/status").status_code == 401
            assert tc.get("/api/v1/rag/status", headers={"X-API-Key": "secret-key-1"}).status_code == 200
            assert tc.get("/api/v1/history/").status_code == 401
