"""Phase 3 tests: LLM capability latching, token metrics, Webhook platforms, Email SMTP/IMAP, LMOVE queues, RunStore."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.redis_client import RedisClient
from app.core.run_store import RunStore
from app.core.scheduler import Scheduler
from app.main import app
from app.services.ai_service import AIService
from app.services.ai_tokens import get_usage_snapshot, reset_usage
from app.services.email_service import EmailService, build_email_html
from app.services.notification_service import NotificationService
from app.services.webhook_formatter import (
    format_webhook_payload,
    inspect_webhook_response,
    render_webhook_template,
)


class TestLlmCapabilityLatchingAndTokens:
    @pytest.mark.asyncio
    async def test_latches_unsupported_temperature_and_records_tokens(self):
        reset_usage()
        AIService._unsupported_temperature.clear()
        AIService._use_max_completion_tokens.clear()

        svc = AIService()
        seen_kwargs = []

        async def fake_create(**kwargs):
            seen_kwargs.append(dict(kwargs))
            if "temperature" in kwargs:
                raise ValueError("Error code: 400 - temperature is unsupported for this reasoning model")
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content="adapted ok"))],
                usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15),
            )

        fake_client = MagicMock()
        fake_client.chat.completions.create = AsyncMock(side_effect=fake_create)

        with patch("openai.AsyncOpenAI", return_value=fake_client):
            res = await svc._invoke_llm_endpoint(
                prompt="hi",
                api_key="k",
                base_url="http://127.0.0.1:8090/v1",
                model="reasoning-x",
                think=True,
                tier="enrich",
                max_tokens=100,
                temperature=0.7,
            )

        assert res["success"] is True
        assert res["content"] == "adapted ok"
        assert len(seen_kwargs) == 2
        assert "temperature" in seen_kwargs[0]
        assert "temperature" not in seen_kwargs[1]
        assert ("http://127.0.0.1:8090/v1", "reasoning-x") in AIService._unsupported_temperature

        snap = get_usage_snapshot()
        assert snap["total_tokens"] == 15
        assert snap["by_tier_model"]["enrich:reasoning-x"]["calls"] == 1

        # Exposed via detailed health check
        tc = TestClient(app)
        health = tc.get("/api/v1/health/detailed").json()
        assert "ai_usage" in health
        assert health["ai_usage"]["total_tokens"] == 15

    @pytest.mark.asyncio
    async def test_latches_max_completion_tokens(self):
        AIService._use_max_completion_tokens.clear()
        svc = AIService()
        seen = []

        async def fake_create(**kwargs):
            seen.append(dict(kwargs))
            if "max_tokens" in kwargs:
                raise ValueError("Unsupported parameter: max_tokens is not supported, use max_completion_tokens")
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content="ok"))],
                usage=None,
            )

        fake_client = MagicMock()
        fake_client.chat.completions.create = AsyncMock(side_effect=fake_create)

        with patch("openai.AsyncOpenAI", return_value=fake_client):
            res = await svc._invoke_llm_endpoint(
                prompt="hi",
                api_key="k",
                base_url="https://api.example.com/v1",
                model="custom-m",
                think=True,
                max_tokens=128,
            )
        assert res["success"] is True
        assert "max_completion_tokens" in seen[1]


class TestWebhookPlatformEngineAndEmail:
    def test_feishu_card_v2_and_template_truncation_and_error_inspection(self):
        notif_data = {
            "subscription_id": "s1",
            "type": "webhook",
            "data": {
                "source": "AI 日报",
                "ai_summary": "今天有重大开源发布。",
                "items": [
                    {
                        "title": "Qwen4 开源",
                        "url": "https://example.com/qwen4",
                        "ai_score": 9.5,
                        "enriched_blocks": [{"id": "summary", "title": "核心摘要", "content": "65K 上下文 130 TPS"}],
                    }
                ],
            },
        }
        card = format_webhook_payload("feishu", notif_data)
        assert card["msg_type"] == "interactive"
        assert card["card"]["schema"] == "2.0"
        panels = [el for el in card["card"]["body"]["elements"] if el.get("tag") == "collapsible_panel"]
        assert len(panels) == 1
        assert "[9.5/10]" in panels[0]["header"]["title"]["content"]

        # DingTalk / Slack / Discord
        assert format_webhook_payload("dingtalk", notif_data)["msgtype"] == "markdown"
        assert "blocks" in format_webhook_payload("slack", notif_data)
        assert "content" in format_webhook_payload("discord", notif_data)

        # Parameterized segment truncation template
        tpl = {"msg": "#{content?limit=12&split=\\n}"}
        rendered = render_webhook_template(tpl, {"content": "line1\nline2\nline3"})
        assert rendered["msg"] == "line1..."

        # 2xx business error inspection
        assert inspect_webhook_response("feishu", 200, '{"code": 0, "msg": "ok"}') == (True, None)
        ok, err = inspect_webhook_response("feishu", 200, '{"code": 19021, "msg": "sign match fail"}')
        assert ok is False and "19021" in err
        ok2, err2 = inspect_webhook_response("dingtalk", 200, '{"errcode": 310000, "errmsg": "keywords not in content"}')
        assert ok2 is False and "310000" in err2
        ok3, err3 = inspect_webhook_response("slack", 200, '{"ok": false, "error": "channel_not_found"}')
        assert ok3 is False and "channel_not_found" in err3

    @pytest.mark.asyncio
    async def test_email_html_escape_delivery_and_imap_sync(self):
        plain, html_body = build_email_html(
            "Tech <RSS>",
            "Summary <script>x</script>",
            [{"title": "A & B", "url": "https://example.com/1", "ai_score": 8.5}],
        )
        assert "&lt;script&gt;" in html_body
        assert "8.5/10" in html_body
        assert "Tech <RSS>" in plain

        notifier = NotificationService()
        with patch("app.services.notification_service.email_service.send_digest", new_callable=AsyncMock, return_value={"success": True, "sent": 1}) as mock_send, \
             patch.object(notifier, "_save_history", new_callable=AsyncMock) as mock_hist:
            res = await notifier.send_notification({
                "subscription_id": "s-email",
                "type": "email",
                "config": {"email_to": ["user@example.com"]},
                "data": {"source": "Daily", "ai_summary": "Hello", "items": []},
            })
        assert res["success"] is True
        mock_send.assert_awaited_once()
        mock_hist.assert_awaited_once()

        # IMAP sync updates Redis set
        fake_redis = MagicMock()
        fake_redis.sadd = AsyncMock()
        fake_redis.srem = AsyncMock()
        email_svc = EmailService()
        with patch.object(settings, "EMAIL_IMAP_ENABLED", True), \
             patch.object(settings, "EMAIL_IMAP_HOST", "imap.example.com"), \
             patch("app.services.email_service.redis_client.redis", fake_redis), \
             patch.object(EmailService, "_poll_imap_sync", return_value=(["new@example.com"], ["old@example.com"])):
            stats = await email_svc.sync_imap_subscriptions()
        assert stats == {"subscribed": 1, "unsubscribed": 1}
        fake_redis.sadd.assert_awaited_once_with("email:subscribers", "new@example.com")
        fake_redis.srem.assert_awaited_once_with("email:subscribers", "old@example.com")


class TestReliableQueueNotificationRetryAndRunStore:
    @pytest.mark.asyncio
    async def test_lmove_reliable_dequeue_ack_and_recovery(self):
        rc = RedisClient()
        payload = json.dumps({"id": "sub-1", "name": "Test"})
        rc.redis = MagicMock()
        rc.redis.lmove = AsyncMock(side_effect=[payload, payload, None])
        rc.redis.lrem = AsyncMock(return_value=1)

        data, raw = await rc.dequeue_subscription_reliable()
        assert data == {"id": "sub-1", "name": "Test"}
        assert raw == payload
        assert await rc.ack_subscription(raw) is True
        rc.redis.lrem.assert_awaited_once()

        recovered = await rc.recover_inflight_subscriptions()
        assert recovered == 1

    @pytest.mark.asyncio
    async def test_notification_retry_up_to_limit(self):
        sched = Scheduler()
        with patch.object(settings, "NOTIFICATION_MAX_RETRIES", 3), \
             patch.object(sched.notification_service, "send_notification", new_callable=AsyncMock, return_value={"success": False, "error": "timeout"}), \
             patch("app.core.scheduler.redis_client.enqueue_notification", new_callable=AsyncMock) as mock_enq:
            await sched.process_notification({"subscription_id": "s1", "type": "telegram", "_notify_attempt": 0})
            assert mock_enq.await_count == 1
            assert mock_enq.await_args.args[0]["_notify_attempt"] == 1

            # Final attempt should NOT re-enqueue
            await sched.process_notification({"subscription_id": "s1", "type": "telegram", "_notify_attempt": 2})
            assert mock_enq.await_count == 1

    @pytest.mark.asyncio
    async def test_run_store_cascading_invalidation_and_runs_api(self):
        mem_kv = {}
        mem_zset = {}

        fake_redis = MagicMock()
        fake_redis.get = AsyncMock(side_effect=lambda k: mem_kv.get(k))
        fake_redis.set = AsyncMock(side_effect=lambda k, v, ex=None: mem_kv.__setitem__(k, v))
        fake_redis.delete = AsyncMock(side_effect=lambda *keys: [mem_kv.pop(k, None) for k in keys])
        fake_redis.zadd = AsyncMock(side_effect=lambda k, mapping: mem_zset.update(mapping))
        fake_redis.zcard = AsyncMock(side_effect=lambda k: len(mem_zset))
        fake_redis.zrevrange = AsyncMock(side_effect=lambda k, s, e: list(reversed(list(mem_zset.keys())))[s : e + 1])

        store = RunStore()
        with patch("app.core.run_store.redis_client.redis", fake_redis):
            rid = "run_20261212_test01"
            await store.save_stage(rid, "sub-1", "raw", [{"title": "A", "content_html": "<p>huge</p>"}])
            await store.save_stage(rid, "sub-1", "scored", [{"title": "A", "ai_score": 8.0}])
            await store.save_stage(rid, "sub-1", "filtered", [{"title": "A", "ai_score": 8.0}])

            # content_html stripped in snapshot
            raw_stage = await store.get_stage(rid, "raw")
            assert "content_html" not in raw_stage[0]

            # Re-saving upstream 'scored' cascades and deletes 'filtered'
            await store.save_stage(rid, "sub-1", "scored", [{"title": "A", "ai_score": 9.0}])
            assert await store.get_stage(rid, "filtered") is None
            meta = await store.get_meta(rid)
            assert meta["stages"] == ["raw", "scored"]

            # Corrupt run entry is safely skipped by list_runs
            mem_zset["run_corrupt_001"] = 9999999999
            mem_kv["run:run_corrupt_001:meta"] = "{not-valid-json"
            runs = await store.list_runs(limit=10)
            assert [r["run_id"] for r in runs] == [rid]

        # /api/v1/runs enforces API key when configured
        tc = TestClient(app)
        with patch.object(settings, "API_KEYS", ["k-runs"]):
            assert tc.get("/api/v1/runs/").status_code == 401
            with patch("app.api.runs.run_store.list_runs", new_callable=AsyncMock, return_value=[]):
                r = tc.get("/api/v1/runs/", headers={"X-API-Key": "k-runs"})
                assert r.status_code == 200
                assert r.json() == {"total": 0, "items": []}
