"""RSS 订阅类型单测：URL 解析、XML 解析、去重处理、API 创建。"""
import pytest
from unittest.mock import AsyncMock, patch

from app.models.subscription import SubscriptionType
from app.schemas.subscription import SubscriptionTypeEnum
from app.services.content_fetcher import (
    resolve_rss_feed_url,
    _parse_rss_xml,
)
from app.services.subscription_service import SubscriptionService

SAMPLE_RSS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
<channel>
<title>Test Feed</title>
<item>
<guid>http://example.com/1</guid>
<title>First Post</title>
<link>http://example.com/1</link>
<pubDate>Mon, 12 Oct 2026 08:00:00 GMT</pubDate>
<author>alice</author>
<description><![CDATA[<p>Hello <b>world</b></p>]]></description>
</item>
<item>
<guid>http://example.com/2</guid>
<title>Second Post</title>
<link>http://example.com/2</link>
<pubDate>Mon, 12 Oct 2026 09:00:00 GMT</pubDate>
<description>Plain text summary here.</description>
</item>
</channel>
</rss>"""


def test_rss_enum_values():
    assert SubscriptionType.RSS == "rss"
    assert SubscriptionTypeEnum.RSS == "rss"


def test_resolve_feed_url_prefers_full_url():
    cfg = {"feed_url": "https://example.com/feed.xml", "rsshub_route": "v2ex/latest"}
    assert resolve_rss_feed_url(cfg) == "https://example.com/feed.xml"


def test_resolve_feed_url_from_rsshub_route():
    cfg = {"rsshub_route": "/v2ex/topics/latest"}
    url = resolve_rss_feed_url(cfg)
    assert url is not None
    assert url.endswith("/v2ex/topics/latest")
    assert "rsshub" in url


def test_resolve_feed_url_none_when_empty():
    assert resolve_rss_feed_url({}) is None
    assert resolve_rss_feed_url({"feed_url": "  "}) is None


def test_parse_rss_xml_normalizes_items():
    parsed = _parse_rss_xml(SAMPLE_RSS, 10)
    assert parsed["feed_title"] == "Test Feed"
    assert len(parsed["items"]) == 2
    first = parsed["items"][0]
    assert first["id"] == "http://example.com/1"
    assert first["title"] == "First Post"
    assert first["author"] == "alice"
    assert "<p>" not in first["summary"] and "Hello" in first["summary"]
    assert parsed["items"][1]["summary"] == "Plain text summary here."


def test_parse_rss_xml_respects_limit():
    parsed = _parse_rss_xml(SAMPLE_RSS, 1)
    assert len(parsed["items"]) == 1


@pytest.mark.asyncio
async def test_process_rss_missing_url():
    svc = SubscriptionService()
    result = await svc._process_rss_subscription({"id": "x", "name": "t", "config": {}})
    assert result["success"] is False
    assert "feed_url" in result["error"]


@pytest.mark.asyncio
async def test_process_rss_new_items_then_dedup():
    svc = SubscriptionService()
    fetch_result = {
        "success": True,
        "items": [
            {"id": "a1", "title": "A", "link": "http://e.com/a1",
             "published": "", "author": "", "summary": "sa"},
            {"id": "a2", "title": "B", "link": "http://e.com/a2",
             "published": "", "author": "", "summary": "sb"},
        ],
        "feed_title": "Demo",
    }
    data = {"id": "sub1", "name": "Demo RSS",
            "config": {"feed_url": "https://example.com/feed.xml", "rss_limit": 5}}
    with patch("app.services.subscription_service.fetch_rss_feed",
               new_callable=AsyncMock) as mock_fetch, \
         patch("app.services.subscription_service.redis_client.get_cache",
               new_callable=AsyncMock) as mock_get, \
         patch("app.services.subscription_service.redis_client.set_cache",
               new_callable=AsyncMock) as mock_set:
        mock_fetch.return_value = fetch_result
        mock_get.return_value = None  # 首轮：无已见缓存
        first = await svc._process_rss_subscription(data)
        assert first["success"] is True
        assert first["needs_notification"] is True
        assert first["data"]["total"] == 2
        assert mock_set.called

        # 第二轮：同样条目已见过 → 不推送
        mock_get.return_value = {"ids": ["a1", "a2"]}
        second = await svc._process_rss_subscription(data)
        assert second["success"] is True
        assert second["needs_notification"] is False
        assert second["data"]["total"] == 0


@pytest.mark.asyncio
async def test_process_rss_fetch_failure():
    svc = SubscriptionService()
    data = {"id": "sub1", "name": "t", "config": {"feed_url": "https://example.com/bad.xml"}}
    with patch("app.services.subscription_service.fetch_rss_feed",
               new_callable=AsyncMock) as mock_fetch:
        mock_fetch.return_value = {"success": False, "error": "HTTP 404"}
        result = await svc._process_rss_subscription(data)
        assert result["success"] is False
        assert result["needs_notification"] is False


def test_create_rss_subscription_via_api():
    from fastapi.testclient import TestClient
    from app.main import app
    from app.core.config import settings
    client = TestClient(app)
    headers = {settings.API_KEY_HEADER: settings.API_KEYS[0]} if settings.API_KEYS else {}
    body = {
        "name": "测试RSS",
        "type": "rss",
        "config": {"rsshub_route": "v2ex/topics/latest", "rss_limit": 5},
        "notification_method": "telegram",
        "ai_style": "normal",
    }
    with patch("app.api.subscriptions.redis_client.save_subscription_data", new_callable=AsyncMock) as mock_save, \
         patch("app.api.subscriptions.redis_client.enqueue_subscription", new_callable=AsyncMock) as mock_enqueue, \
         patch("app.api.subscriptions.redis_client.set_subscription_status", new_callable=AsyncMock):
        mock_save.return_value = True
        mock_enqueue.return_value = True
        resp = client.post("/api/v1/subscriptions/", json=body, headers=headers)
        assert resp.status_code == 201
        assert resp.json()["type"] == "rss"


def _make_polling():
    from app.services.telegram_polling import TelegramPolling
    tp = TelegramPolling.__new__(TelegramPolling)
    sent = []

    async def fake_send(chat_id, text):
        sent.append(text)

    tp._send_text = fake_send
    return tp, sent


@pytest.mark.asyncio
async def test_cmd_add_rss_creates_and_triggers():
    tp, sent = _make_polling()
    calls = []

    async def fake_api(method, path, body=None):
        calls.append((method, path, body))
        if method == "POST" and path == "/api/v1/subscriptions/":
            assert body["type"] == "rss"
            assert body["config"]["feed_url"] == "https://example.com/feed.xml"
            assert body["config"]["rss_limit"] == 5
            return {"id": "rss-1", "name": body["name"]}
        if path.endswith("/trigger"):
            return {"message": "已触发"}
        raise AssertionError(path)

    tp._call_api = fake_api
    with patch("app.services.telegram_polling.fetch_rss_feed",
               new_callable=AsyncMock) as mock_fetch:
        mock_fetch.return_value = {"success": True, "feed_title": "Demo Feed", "items": []}
        await tp._cmd_add_rss(123, ["https://example.com/feed.xml", "Demo", "5"])
    assert any("RSS订阅已创建" in t for t in sent)
    assert any(p.endswith("/trigger") for _, p, _ in calls)


@pytest.mark.asyncio
async def test_cmd_add_rss_route_shorthand_and_default_name():
    tp, sent = _make_polling()
    captured = {}

    async def fake_api(method, path, body=None):
        if method == "POST" and path == "/api/v1/subscriptions/":
            captured.update(body)
            return {"id": "rss-2", "name": body["name"]}
        return {"message": "已触发"}

    tp._call_api = fake_api
    with patch("app.services.telegram_polling.fetch_rss_feed",
               new_callable=AsyncMock) as mock_fetch:
        mock_fetch.return_value = {"success": True, "feed_title": "Route Feed", "items": []}
        await tp._cmd_add_rss(123, ["telegram/channel/xxx"])
    from app.core.config import settings
    assert captured["config"]["feed_url"] == f"{settings.RSSHUB_BASE_URL}/telegram/channel/xxx"
    assert captured["name"] == "Route Feed"
    assert captured["config"]["rss_limit"] == 10


@pytest.mark.asyncio
async def test_cmd_add_rss_bad_feed_creates_nothing():
    tp, sent = _make_polling()
    called = []

    async def fake_api(method, path, body=None):
        called.append(path)
        return {}

    tp._call_api = fake_api
    with patch("app.services.telegram_polling.fetch_rss_feed",
               new_callable=AsyncMock) as mock_fetch:
        mock_fetch.return_value = {"success": False, "error": "HTTP 404"}
        await tp._cmd_add_rss(123, ["https://example.com/dead.xml"])
    assert called == []
    assert any("校验失败" in t for t in sent)


@pytest.mark.asyncio
async def test_cmd_add_rss_usage_without_args():
    tp, sent = _make_polling()
    await tp._cmd_add_rss(123, [])
    assert any("用法" in t for t in sent)
