import pytest
from fastapi.testclient import TestClient
from unittest.mock import AsyncMock, patch, MagicMock
import json

from app.main import app
from app.core.config import settings

client = TestClient(app)


def _auth_header():
    if settings.API_KEYS:
        return {settings.API_KEY_HEADER: settings.API_KEYS[0]}
    return {}


def test_root_endpoint():
    response = client.get("/")
    assert response.status_code == 200
    data = response.json()
    assert "service" in data
    assert data["service"] == "AI自动化订阅助手"


def test_health_check():
    response = client.get("/api/v1/health/")
    assert response.status_code == 200
    data = response.json()
    assert "status" in data
    assert "version" in data
    assert "redis_connected" in data


@pytest.mark.asyncio
async def test_create_subscription():
    subscription_data = {
        "name": "测试订阅",
        "description": "这是一个测试订阅",
        "type": "news",
        "config": {"keywords": ["科技", "AI"], "frequency": "daily"},
        "webhook_url": "https://example.com/webhook",
        "notification_method": "webhook",
        "max_retries": 3,
        "metadata": {},
        "tags": ["test", "news"],
    }

    with patch("app.api.subscriptions.redis_client.save_subscription_data", new_callable=AsyncMock) as mock_save, \
         patch("app.api.subscriptions.redis_client.enqueue_subscription", new_callable=AsyncMock) as mock_enqueue, \
         patch("app.api.subscriptions.redis_client.set_subscription_status", new_callable=AsyncMock):

        mock_save.return_value = True
        mock_enqueue.return_value = True

        response = client.post("/api/v1/subscriptions/", json=subscription_data, headers=_auth_header())
        assert response.status_code == 201

        data = response.json()
        assert "id" in data
        assert data["name"] == subscription_data["name"]
        assert data["type"] == subscription_data["type"]
        assert data["status"] == "pending"


def test_list_subscriptions():
    with patch("app.api.subscriptions.redis_client.redis") as mock_redis, \
         patch("app.api.subscriptions.redis_client.get_subscription_data", new_callable=AsyncMock) as mock_get:

        mock_redis.keys = AsyncMock(return_value=[])
        mock_get.return_value = None

        response = client.get("/api/v1/subscriptions/")
        assert response.status_code == 200

        data = response.json()
        assert "total" in data
        assert "page" in data
        assert "items" in data
        assert data["total"] == 0


def test_get_subscription_not_found():
    with patch("app.api.subscriptions.redis_client.get_subscription_data", new_callable=AsyncMock) as mock_get:
        mock_get.return_value = None
        response = client.get("/api/v1/subscriptions/nonexistent-id")
        assert response.status_code == 404


def test_trigger_subscription():
    sub_data = {
        "id": "test-id-123",
        "name": "触发测试订阅",
        "type": "news",
        "status": "pending",
        "config": {},
        "webhook_url": None,
        "notification_method": "webhook",
        "cron_expression": None,
        "ai_style": "normal",
        "ai_temperature": None,
        "ai_prompt_template": None,
        "max_retries": 3,
        "created_at": "2026-01-01T00:00:00",
        "updated_at": "2026-01-01T00:00:00",
        "metadata": {},
        "tags": [],
    }

    with patch("app.api.subscriptions.redis_client.get_subscription_data", new_callable=AsyncMock) as mock_get, \
         patch("app.api.subscriptions.redis_client.enqueue_subscription", new_callable=AsyncMock) as mock_enqueue, \
         patch("app.api.subscriptions.redis_client.set_subscription_status", new_callable=AsyncMock):

        mock_get.return_value = sub_data
        mock_enqueue.return_value = True

        response = client.post("/api/v1/subscriptions/test-id-123/trigger", headers=_auth_header())
        assert response.status_code == 200

        trigger_data = response.json()
        assert "message" in trigger_data
        assert "test-id-123" in trigger_data["subscription_id"]


def test_webhook_test_endpoint():
    test_payload = {
        "subscription_id": "test-id",
        "event_type": "test_event",
        "data": {"message": "测试消息"},
        "timestamp": "2024-01-01T00:00:00",
        "signature": "test-signature",
    }

    response = client.post("/api/v1/webhooks/test", json=test_payload)
    assert response.status_code == 200

    data = response.json()
    assert data["status"] == "success"
    assert data["event_type"] == test_payload["event_type"]


def test_detailed_health_check():
    response = client.get("/api/v1/health/detailed")
    assert response.status_code == 200

    data = response.json()
    assert "status" in data
    assert "system" in data
    assert "process" in data
    assert "redis" in data
    assert "application" in data


def test_readiness_probe():
    response = client.get("/api/v1/health/readiness")
    assert response.status_code == 200

    data = response.json()
    assert "status" in data
    assert "dependencies" in data


def test_liveness_probe():
    response = client.get("/api/v1/health/liveness")
    assert response.status_code == 200

    data = response.json()
    assert data["status"] == "alive"


def test_metrics_endpoint():
    response = client.get("/api/v1/health/metrics")
    assert response.status_code == 200

    data = response.json()
    assert "metrics" in data


def test_subscription_status():
    sub_data = {
        "id": "status-test-id",
        "name": "状态测试订阅",
        "type": "news",
        "status": "pending",
        "config": {},
        "webhook_url": None,
        "notification_method": "webhook",
        "cron_expression": None,
        "ai_style": "normal",
        "ai_temperature": None,
        "ai_prompt_template": None,
        "max_retries": 3,
        "created_at": "2026-01-01T00:00:00",
        "updated_at": "2026-01-01T00:00:00",
        "metadata": {},
        "tags": [],
    }

    with patch("app.api.subscriptions.redis_client.get_subscription_data", new_callable=AsyncMock) as mock_get, \
         patch("app.api.subscriptions.redis_client.get_subscription_status", new_callable=AsyncMock) as mock_status, \
         patch("app.api.subscriptions.redis_client.set_subscription_status", new_callable=AsyncMock):

        mock_get.return_value = sub_data
        mock_status.return_value = {"status": "processing", "updated_at": "2026-01-01T00:00:00"}

        response = client.get("/api/v1/subscriptions/status-test-id/status")
        assert response.status_code == 200

        status_data = response.json()
        assert "subscription_id" in status_data
        assert "status" in status_data


def test_retry_subscription():
    sub_data = {
        "id": "retry-test-id",
        "name": "重试测试订阅",
        "type": "news",
        "status": "failed",
        "config": {},
        "webhook_url": None,
        "notification_method": "webhook",
        "cron_expression": None,
        "ai_style": "normal",
        "ai_temperature": None,
        "ai_prompt_template": None,
        "max_retries": 3,
        "created_at": "2026-01-01T00:00:00",
        "updated_at": "2026-01-01T00:00:00",
        "metadata": {},
        "tags": [],
    }

    with patch("app.api.subscriptions.redis_client.get_subscription_data", new_callable=AsyncMock) as mock_get, \
         patch("app.api.subscriptions.redis_client.enqueue_subscription", new_callable=AsyncMock) as mock_enqueue, \
         patch("app.api.subscriptions.redis_client.set_subscription_status", new_callable=AsyncMock), \
         patch("app.api.subscriptions.redis_client.clear_retry_count", new_callable=AsyncMock):

        mock_get.return_value = sub_data
        mock_enqueue.return_value = True

        response = client.post("/api/v1/subscriptions/retry-test-id/retry", headers=_auth_header())
        assert response.status_code == 200

        retry_data = response.json()
        assert "message" in retry_data
        assert "retry-test-id" in retry_data["subscription_id"]


def test_auth_required_when_configured():
    if not settings.API_KEYS:
        pytest.skip("API_KEYS未配置，跳过认证测试")
    response = client.post("/api/v1/subscriptions/", json={"name": "test", "type": "news"})
    assert response.status_code == 401


def test_list_skips_subscriptions_with_invalid_type():
    """Regression: stale subs with unknown type must not 500 the whole list."""
    valid_sub = {
        "id": "valid-sub-id",
        "name": "Valid Sub",
        "type": "news",
        "status": "active",
        "config": {},
        "notification_method": "telegram",
        "ai_style": "normal",
        "max_retries": 3,
        "metadata": {},
        "tags": [],
    }
    invalid_sub = {
        "id": "bad-sub-id",
        "name": "Stale Legacy",
        "type": "stale_legacy_type",
        "status": "active",
        "config": {},
        "notification_method": "telegram",
        "ai_style": "normal",
        "max_retries": 3,
        "metadata": {},
        "tags": [],
    }

    async def fake_get_all_ids():
        return ["valid-sub-id", "bad-sub-id"]

    async def fake_get_data(sub_id):
        return {"valid-sub-id": valid_sub, "bad-sub-id": invalid_sub}.get(sub_id)

    with patch("app.api.subscriptions.redis_client.get_all_subscription_ids",
               new_callable=AsyncMock, side_effect=fake_get_all_ids), \
         patch("app.api.subscriptions.redis_client.get_subscription_data",
               new_callable=AsyncMock, side_effect=fake_get_data):
        response = client.get("/api/v1/subscriptions/")

    assert response.status_code == 200, response.text
    data = response.json()
    assert data["total"] == 1, f"Expected only the valid sub, got total={data['total']}"
    assert len(data["items"]) == 1
    assert data["items"][0]["id"] == "valid-sub-id"
    assert data["items"][0]["type"] == "news"


def test_list_returns_empty_when_all_subs_invalid():
    """All subs have invalid type: /list returns 200 with total=0, not 500."""
    invalid_sub = {
        "id": "bad-1",
        "name": "Stale Legacy",
        "type": "stale_legacy_type",
        "status": "active",
        "config": {},
        "notification_method": "telegram",
        "ai_style": "normal",
        "max_retries": 3,
        "metadata": {},
        "tags": [],
    }

    with patch("app.api.subscriptions.redis_client.get_all_subscription_ids",
               new_callable=AsyncMock, return_value=["bad-1"]), \
         patch("app.api.subscriptions.redis_client.get_subscription_data",
               new_callable=AsyncMock, return_value=invalid_sub):
        response = client.get("/api/v1/subscriptions/")

    assert response.status_code == 200
    assert response.json()["total"] == 0


@pytest.mark.asyncio
async def test_create_lingowhale_subscription():
    """创建语鲸每日专属日报订阅 - 验证类型注册与入队"""
    subscription_data = {
        "name": "语鲸每日日报",
        "description": "我的语鲸专属日报",
        "type": "lingowhale",
        "config": {
            "lingowhale_limit": 3,
            "include_detail": False,
        },
        "webhook_url": None,
        "notification_method": "telegram",
        "ai_style": "normal",
        "max_retries": 3,
        "metadata": {},
        "tags": ["lingowhale", "daily"],
    }

    with patch("app.api.subscriptions.redis_client.save_subscription_data", new_callable=AsyncMock) as mock_save, \
         patch("app.api.subscriptions.redis_client.enqueue_subscription", new_callable=AsyncMock) as mock_enqueue, \
         patch("app.api.subscriptions.redis_client.set_subscription_status", new_callable=AsyncMock) as mock_status:

        mock_save.return_value = True
        mock_enqueue.return_value = True

        response = client.post(
            "/api/v1/subscriptions/",
            json=subscription_data,
            headers=_auth_header(),
        )
        assert response.status_code == 201, response.text

        data = response.json()
        assert data["type"] == "lingowhale"
        assert data["notification_method"] == "telegram"
        assert data["status"] == "pending"
        assert mock_enqueue.call_count == 1
        assert mock_status.call_count == 1
        enqueued_payload = mock_enqueue.call_args[0][0]
        assert enqueued_payload["type"] == "lingowhale"
        assert enqueued_payload["config"]["lingowhale_limit"] == 3


@pytest.mark.asyncio
async def test_lingowhale_subscription_processing_success():
    """语鲸订阅处理成功路径 - 列表+详情抓取，产出可推送数据"""
    from app.services.subscription_service import SubscriptionService

    all_payload = {
        "success": True,
        "items": [
            {
                "title": "06-01 专属日报",
                "url": "",
                "daily_id": "daily-abc",
                "summary": "今日重点：科技 / 财经",
                "image": "https://cdn.lingowhale.com/surface/abc.jpg",
                "voice_url": "https://cdn.lingowhale.com/voice/abc.mp3",
                "published_at": 1717200000,
                "user_sub_channel_cnt": 12,
                "sub_channel_update_cnt": 5,
                "group_topic_cnt": 3,
                "user_nickname": "测试用户",
                "blocks": [
                    {"theme": "AI", "contents": [{"entry_list": [
                        {"bold_content": "GPT-5 发布", "name": "OpenAI", "content": "GPT-5 发布详情", "surface_url": []}
                    ]}]}
                ],
                "columnar_blocks": [{"theme": "AI", "percent": 80, "color": "#fff"}],
                "has_read": False,
            }
        ],
        "count": 1,
        "source": "lingowhale_daily",
        "pages_fetched": 1,
        "has_more": False,
        "subscribe_count": 42,
        "error": None,
    }

    with patch("app.services.subscription_service.fetch_lingowhale_daily_all", new_callable=AsyncMock) as mock_all:
        mock_all.return_value = all_payload

        svc = SubscriptionService()
        result = await svc._process_lingowhale_daily({
            "id": "sub-lw-1",
            "name": "语鲸测试",
            "type": "lingowhale",
            "config": {"lingowhale_limit": 0, "include_detail": True, "lingowhale_use_ai": False},
        })

        assert result["success"] is True
        assert result["needs_notification"] is True
        data = result["data"]
        assert data["source"] == "语鲸测试"
        assert data["total"] == 1
        assert data["items"][0]["daily_id"] == "daily-abc"
        assert data["items"][0]["blocks"][0]["theme"] == "AI"
        assert data["items"][0]["columnar_blocks"][0]["percent"] == 80
        assert data["lingowhale_pages_fetched"] == 1
        assert data["lingowhale_has_more"] is False
        assert data["lingowhale_subscribe_count"] == 42
        assert "06-01 专属日报" in data["summary"]
        assert mock_all.call_count == 1


@pytest.mark.asyncio
async def test_lingowhale_subscription_processing_list_failure():
    """语鲸订阅处理失败路径 - 列表抓取失败时不推送"""
    from app.services.subscription_service import SubscriptionService

    with patch("app.services.subscription_service.fetch_lingowhale_daily_all", new_callable=AsyncMock) as mock_all:
        mock_all.return_value = {
            "success": False,
            "error": "login id token failure (code=10010)",
            "items": [],
            "count": 0,
        }

        svc = SubscriptionService()
        result = await svc._process_lingowhale_daily({
            "id": "sub-lw-2",
            "name": "语鲸测试",
            "type": "lingowhale",
            "config": {"lingowhale_limit": 0},
        })

        assert result["success"] is False
        assert result["needs_notification"] is False
        assert "10010" in result["error"]


@pytest.mark.asyncio
async def test_lingowhale_fetcher_no_token_returns_error():
    """fetch_lingowhale_daily 未配置 token 时直接返回错误，不发请求"""
    from app.services.content_fetcher import fetch_lingowhale_daily

    with patch.object(settings, "LINGOWHALE_TOKEN", None), \
         patch.object(settings, "LINGOWHALE_B_ID", "fake-b-id"):
        result = await fetch_lingowhale_daily(user_id="u-1")
    assert result["success"] is False
    assert "token" in result["error"]
    assert result["items"] == []


@pytest.mark.asyncio
async def test_lingowhale_fetcher_no_b_id_returns_error():
    """fetch_lingowhale_daily 未配置 b-id 时直接返回错误（避免触发 10010）"""
    from app.services.content_fetcher import fetch_lingowhale_daily

    with patch.object(settings, "LINGOWHALE_TOKEN", "fake.jwt.token"), \
         patch.object(settings, "LINGOWHALE_B_ID", ""):
        result = await fetch_lingowhale_daily(user_id="u-1")
    assert result["success"] is False
    assert "b-id" in result["error"]


def test_lingowhale_jwt_decoder_extracts_uid_and_pid():
    """_decode_lingowhale_jwt 正确提取 Uid / Pid"""
    from app.services.content_fetcher import _decode_lingowhale_jwt

    AT = (
        "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
        "eyJCdWZmZXJUaW1lIjo2MDQ4MDAsImlzcyI6ImFjY2Vzc190b2tlbiIsImV4cCI6MTc4MTUyODMwMSwibmJmIjoxNzgwMzE4NzAxLCJVaWQiOiJkNjE4MTFiZmM4NTc0ZDQxYjZlY2Q1MTJiNzFjOWU5OCIsIlBpZCI6IjNjNzRlMjVhZTMwNzQ1YmNiMmVjMjdmY2Q1NjRhZDAyIiwiR2lkIjozLCJTdWJHaWQiOjMwMiwiUGhvbmUiOiIiLCJVc2VyTmFtZSI6IumAjemBpSJ9."
        "_ifEJ0yTWamoUPSQI9DEdrXUy9D4yrdIwngum_--_MI"
    )
    claims = _decode_lingowhale_jwt(AT)
    assert claims["Uid"] == "d61811bfc8574d41b6ecd512b71c9e98"
    assert claims["Pid"] == "3c74e25ae30745bcb2ec27fcd564ad02"
    assert claims["iss"] == "access_token"
    assert _decode_lingowhale_jwt("not.a.jwt.extra") == {}
    assert _decode_lingowhale_jwt("") == {}


def test_lingowhale_auth_headers_build_complete_set():
    """_build_lingowhale_auth_headers 输出包含全部 5 个必需头"""
    from app.services.content_fetcher import _build_lingowhale_auth_headers

    AT = (
        "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
        "eyJCdWZmZXJUaW1lIjo2MDQ4MDAsImlzcyI6ImFjY2Vzc190b2tlbiIsImV4cCI6MTc4MTUyODMwMSwibmJmIjoxNzgwMzE4NzAxLCJVaWQiOiJkNjE4MTFiZmM4NTc0ZDQxYjZlY2Q1MTJiNzFjOWU5OCIsIlBpZCI6IjNjNzRlMjVhZTMwNzQ1YmNiMmVjMjdmY2Q1NjRhZDAyIiwiR2lkIjozLCJTdWJHaWQiOjMwMiwiUGhvbmUiOiIiLCJVc2VyTmFtZSI6IumAjemBpSJ9."
        "_ifEJ0yTWamoUPSQI9DEdrXUy9D4yrdIwngum_--_MI"
    )
    with patch.object(settings, "LINGOWHALE_TOKEN", AT), \
         patch.object(settings, "LINGOWHALE_AUTH_TOKEN", ""), \
         patch.object(settings, "LINGOWHALE_B_ID", "test-b-id-32chars-xxxxxxxxxxxx"):
        h = _build_lingowhale_auth_headers()
    assert h["access-token"] == AT
    assert h["auth-token"] == AT
    assert h["b-id"] == "test-b-id-32chars-xxxxxxxxxxxx"
    assert h["u-id"] == "3c74e25ae30745bcb2ec27fcd564ad02"
    assert h["web-site"] == "web"
    assert h["Content-Type"] == "application/json"


def test_lingowhale_type_registered_in_enums():
    """验证 LINGOWHALE 已注册到两个枚举"""
    from app.models.subscription import SubscriptionType
    from app.schemas.subscription import SubscriptionTypeEnum

    assert SubscriptionType.LINGOWHALE.value == "lingowhale"
    assert SubscriptionTypeEnum.LINGOWHALE.value == "lingowhale"
    assert "lingowhale" in {member.value for member in SubscriptionType}
    assert "lingowhale" in {member.value for member in SubscriptionTypeEnum}


def test_set_lingowhale_credentials_updates_settings():
    """set_lingowhale_credentials 动态更新 settings, 后续调用立即生效"""
    from app.services.content_fetcher import (
        set_lingowhale_credentials, _build_lingowhale_auth_headers,
    )

    AT = (
        "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
        "eyJCdWZmZXJUaW1lIjo2MDQ4MDAsImlzcyI6ImFjY2Vzc190b2tlbiIsImV4cCI6MTc4MTUyODMwMSwibmJmIjoxNzgwMzE4NzAxLCJVaWQiOiJkNjE4MTFiZmM4NTc0ZDQxYjZlY2Q1MTJiNzFjOWU5OCIsIlBpZCI6IjNjNzRlMjVhZTMwNzQ1YmNiMmVjMjdmY2Q1NjRhZDAyIiwiR2lkIjozLCJTdWJHaWQiOjMwMiwiUGhvbmUiOiIiLCJVc2VyTmFtZSI6IumAjemBpSJ9."
        "_ifEJ0yTWamoUPSQI9DEdrXUy9D4yrdIwngum_--_MI"
    )
    original_token = settings.LINGOWHALE_TOKEN
    original_bid = settings.LINGOWHALE_B_ID
    try:
        settings.LINGOWHALE_TOKEN = ""
        settings.LINGOWHALE_B_ID = ""
        result = set_lingowhale_credentials(token=AT, b_id="new-bid-32chars-xxxxxxxxxxxx")
        assert result["success"] is True
        assert "LINGOWHALE_TOKEN" in result["updated"]
        assert "LINGOWHALE_B_ID" in result["updated"]
        assert settings.LINGOWHALE_TOKEN == AT
        assert settings.LINGOWHALE_B_ID == "new-bid-32chars-xxxxxxxxxxxx"
        assert settings.LINGOWHALE_AUTH_TOKEN == AT
        assert settings.LINGOWHALE_USER_ID == "d61811bfc8574d41b6ecd512b71c9e98"
        h = _build_lingowhale_auth_headers()
        assert h["b-id"] == "new-bid-32chars-xxxxxxxxxxxx"
        assert h["access-token"] == AT
    finally:
        settings.LINGOWHALE_TOKEN = original_token
        settings.LINGOWHALE_B_ID = original_bid


def test_set_lingowhale_credentials_rejects_invalid_token():
    """无效 JWT 格式应返回错误, 不修改 settings"""
    from app.services.content_fetcher import set_lingowhale_credentials

    UNCHANGED = "unchanged-marker"
    original = settings.LINGOWHALE_TOKEN
    try:
        settings.LINGOWHALE_TOKEN = UNCHANGED
        assert set_lingowhale_credentials(token="not-a-jwt")["success"] is False
        assert set_lingowhale_credentials(token="only.two")["success"] is False
        assert settings.LINGOWHALE_TOKEN == UNCHANGED
    finally:
        settings.LINGOWHALE_TOKEN = original


@pytest.mark.asyncio
async def test_lingowhale_credentials_endpoint_requires_auth():
    """POST /api/v1/lingowhale/credentials 不带 API Key 时返回 401 (若已配置)"""
    from app.main import app

    with patch.object(settings, "API_KEYS", ["test-key-123"]):
        client = TestClient(app)
        response = client.post("/api/v1/lingowhale/credentials", json={"b_id": "x"})
        assert response.status_code == 401


@pytest.mark.asyncio
async def test_lingowhale_credentials_endpoint_updates_with_auth():
    """POST /api/v1/lingowhale/credentials 带正确 API Key 时更新成功"""
    from app.main import app

    AT = (
        "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
        "eyJCdWZmZXJUaW1lIjo2MDQ4MDAsImlzcyI6ImFjY2Vzc190b2tlbiIsImV4cCI6MTc4MTUyODMwMSwibmJmIjoxNzgwMzE4NzAxLCJVaWQiOiJkNjE4MTFiZmM4NTc0ZDQxYjZlY2Q1MTJiNzFjOWU5OCIsIlBpZCI6IjNjNzRlMjVhZTMwNzQ1YmNiMmVjMjdmY2Q1NjRhZDAyIiwiR2lkIjozLCJTdWJHaWQiOjMwMiwiUGhvbmUiOiIiLCJVc2VyTmFtZSI6IumAjemBpSJ9."
        "_ifEJ0yTWamoUPSQI9DEdrXUy9D4yrdIwngum_--_MI"
    )
    original_token = settings.LINGOWHALE_TOKEN
    original_bid = settings.LINGOWHALE_B_ID
    try:
        with patch.object(settings, "API_KEYS", ["test-key-123"]):
            client = TestClient(app)
            response = client.post(
                "/api/v1/lingowhale/credentials",
                json={"token": AT, "b_id": "endpoint-bid-32chars-xxxxxxxxx", "persist": False},
                headers={"X-API-Key": "test-key-123"},
            )
            assert response.status_code == 200
            data = response.json()
            assert data["success"] is True
            assert data["persisted"] is False
            assert "LINGOWHALE_TOKEN" in data["updated"]
            assert settings.LINGOWHALE_TOKEN == AT
            assert settings.LINGOWHALE_B_ID == "endpoint-bid-32chars-xxxxxxxxx"
    finally:
        settings.LINGOWHALE_TOKEN = original_token
        settings.LINGOWHALE_B_ID = original_bid


@pytest.mark.asyncio
async def test_lingowhale_daily_all_paginates_until_exhausted():
    """fetch_lingowhale_daily_all 自动跟随 cursor 直到 has_more=False"""
    from app.services.content_fetcher import fetch_lingowhale_daily_all

    page_responses = [
        {
            "success": True, "items": [{"daily_id": "d0", "title": "日报0"}],
            "count": 1, "next_cursor": "page2", "has_more": True,
            "subscribe_count": 5, "has_trigger_daily": True,
        },
        {
            "success": True, "items": [{"daily_id": "d-final", "title": "最后一篇"}],
            "count": 1, "next_cursor": None, "has_more": False,
            "subscribe_count": 5, "has_trigger_daily": True,
        },
    ]
    call_count = {"n": 0}

    async def fake_fetch(user_id=None, cursor=None, limit=10):
        idx = call_count["n"]
        call_count["n"] += 1
        if idx >= len(page_responses):
            return page_responses[-1]
        return page_responses[idx]

    with patch("app.services.content_fetcher.fetch_lingowhale_daily", side_effect=fake_fetch), \
         patch.object(settings, "LINGOWHALE_TOKEN", "fake.jwt.token"), \
         patch.object(settings, "LINGOWHALE_B_ID", "fake-bid-32chars-xxxxxxxxxxxx"), \
         patch.object(settings, "LINGOWHALE_USER_ID", "fake-uid"):
        result = await fetch_lingowhale_daily_all(page_size=2, max_pages=10)
    assert result["success"] is True
    assert result["count"] == 2
    assert [it["daily_id"] for it in result["items"]] == ["d0", "d-final"]
    assert result["pages_fetched"] == 2
    assert result["has_more"] is False
    assert call_count["n"] == 2


@pytest.mark.asyncio
async def test_lingowhale_daily_all_respects_max_pages_safety():
    """fetch_lingowhale_daily_all 超过 max_pages 停止 (防失控)"""
    from app.services.content_fetcher import fetch_lingowhale_daily_all

    async def infinite_pages(user_id=None, cursor=None, limit=10):
        return {
            "success": True, "items": [{"daily_id": "x", "title": "t"}],
            "count": 1, "next_cursor": "always-more", "has_more": True,
            "subscribe_count": 99, "has_trigger_daily": True,
        }

    with patch("app.services.content_fetcher.fetch_lingowhale_daily", side_effect=infinite_pages), \
         patch.object(settings, "LINGOWHALE_TOKEN", "fake.jwt.token"), \
         patch.object(settings, "LINGOWHALE_B_ID", "fake-bid-32chars-xxxxxxxxxxxx"), \
         patch.object(settings, "LINGOWHALE_USER_ID", "fake-uid"):
        result = await fetch_lingowhale_daily_all(page_size=1, max_pages=3)
    assert result["pages_fetched"] == 3
    assert result["count"] == 3
    assert result["has_more"] is True


def test_lingowhale_flatten_to_summary_includes_themes_and_articles():
    """_flatten_lingowhale_detail_to_summary 把 blocks/columnar_blocks/rec_reason 拍成 AI 可读文本"""
    from app.services.content_fetcher import _flatten_lingowhale_detail_to_summary

    inner = {
        "rec_reason": "很高兴见到你 👋 小鲸已整理出今日日报",
        "columnar_blocks": [
            {"theme": "AI技术进展", "percent": 28, "color": "#C4302E"},
            {"theme": "AI与写作", "percent": 14, "color": "#30A863"},
        ],
        "blocks": [
            {
                "theme": "AI技术进展",
                "contents": [
                    {
                        "content": "OpenAI发布新模型",
                        "entry_list": [
                            {
                                "bold_content": "GPT-5 正式发布",
                                "content": "上下文窗口提升至 100 万 token",
                                "name": "OpenAI Blog",
                            },
                            {
                                "bold_content": "Claude 4 升级",
                                "content": "推理能力提升 30%",
                                "name": "Anthropic News",
                            },
                        ],
                    }
                ],
            },
            {
                "theme": "AI与写作",
                "contents": [
                    {
                        "content": "AI 写作工具对比",
                        "entry_list": [
                            {
                                "bold_content": "",
                                "content": "Notion AI 接入 GPT-5",
                                "name": "Notion Changelog",
                            }
                        ],
                    }
                ],
            },
        ],
    }
    out = _flatten_lingowhale_detail_to_summary(inner, fallback="旧摘要")
    assert "GPT-5 正式发布" in out
    assert "主题分布" in out and "AI技术进展 28%" in out
    assert "【AI技术进展】" in out
    assert "Claude 4 升级" in out and "Anthropic News" in out
    assert "Notion AI 接入 GPT-5" in out
    assert "OpenAI Blog" in out
    assert out.count("•") >= 3


def test_lingowhale_flatten_to_summary_empty_returns_fallback():
    """空详情应回退到列表接口的简短 summary"""
    from app.services.content_fetcher import _flatten_lingowhale_detail_to_summary

    assert _flatten_lingowhale_detail_to_summary({}, fallback="你已获悉 11 频道") == "你已获悉 11 频道"
    assert _flatten_lingowhale_detail_to_summary({"blocks": [], "columnar_blocks": []}) == ""


@pytest.mark.asyncio
async def test_lingowhale_daily_all_populates_flattened_summary():
    """fetch_lingowhale_daily_all 拉详情后应把内容拍平到 item.summary"""
    from app.services.content_fetcher import fetch_lingowhale_daily_all

    fake_list = {
        "success": True, "items": [{"daily_id": "abc", "title": "05-30 日报"}],
        "count": 1, "next_cursor": None, "has_more": False,
        "subscribe_count": 5, "has_trigger_daily": True,
    }
    fake_detail = {
        "success": True,
        "data": {
            "lingowhale_daily": {
                "blocks": [
                    {"theme": "AI", "contents": [{"entry_list": [
                        {"bold_content": "头条", "content": "重要新闻", "name": "源"},
                    ]}]}
                ],
                "columnar_blocks": [{"theme": "AI", "percent": 100}],
                "rec_reason": "今日 AI 热点",
            }
        },
    }
    with patch("app.services.content_fetcher.fetch_lingowhale_daily", AsyncMock(return_value=fake_list)), \
         patch("app.services.content_fetcher.fetch_lingowhale_daily_detail", AsyncMock(return_value=fake_detail)), \
         patch.object(settings, "LINGOWHALE_TOKEN", "fake.jwt.token"), \
         patch.object(settings, "LINGOWHALE_B_ID", "fake-bid-32chars-xxxxxxxxxxxx"), \
         patch.object(settings, "LINGOWHALE_USER_ID", "fake-uid"):
        result = await fetch_lingowhale_daily_all(page_size=10, max_pages=10, include_detail=True, detail_max_pages=0)
    assert result["success"] is True
    assert result["count"] == 1
    item = result["items"][0]
    assert "导语" not in item.get("summary", "")
    assert "今日 AI 热点" in item.get("rec_reason", "")
    assert "头条" in item["summary"]
    assert "重要新闻" in item["summary"]
    assert item["blocks"][0]["theme"] == "AI"


def test_tg_type_display_includes_lingowhale():
    """TYPE_DISPLAY 映射订阅类型为中文友好名 (TG /list 和 /status 使用)"""
    from app.services.telegram_polling import TelegramPolling

    td = TelegramPolling.TYPE_DISPLAY
    assert td["lingowhale"] == "语鲸日报"
    assert td["news"] == "news"
    assert td["folo"] == "folo"
    assert "lingowhale" in td
    assert len(td) >= 7


@pytest.mark.asyncio
async def test_tg_create_lingowhale_subscription_body():
    """TG /subscribe 流程走到 lingowhale 时 _create_subscription 构建的 body 包含 lingowhale_limit"""
    from app.services.telegram_polling import TelegramPolling

    tp = TelegramPolling.__new__(TelegramPolling)
    tp.bot_token = ""
    tp._session = None
    tp._subscribe_sessions = {}
    tp._list_callbacks = {}
    tp._undo_callbacks = {}
    tp._user_states = {}
    tp._offset = 0
    tp._last_seen_ts = {}

    sent_texts = []
    tp._send_text = AsyncMock(side_effect=lambda cid, t: sent_texts.append(t))

    captured = {}
    async def fake_call_api(method, path, body=None):
        captured["method"] = method
        captured["path"] = path
        captured["body"] = body
        return {"id": "fake-id-001"}
    tp._call_api = fake_call_api

    tp._subscribe_sessions[12345] = {
        "step": "ask_lingowhale_limit",
        "data": {
            "name": "我的语鲸",
            "type": "lingowhale",
            "ai_style": "normal",
            "notification_method": "telegram",
            "lingowhale_limit": 3,
        },
    }
    await tp._handle_subscribe_conversation(chat_id=12345, text="3")

    # 现在会先到 ask_schedule 步骤，选择 1=手动触发
    assert tp._subscribe_sessions[12345]["step"] == "ask_schedule"
    await tp._handle_subscribe_conversation(chat_id=12345, text="1")

    assert captured["method"] == "POST"
    assert captured["path"] == "/api/v1/subscriptions/"
    body = captured["body"]
    assert body["name"] == "我的语鲸"
    assert body["type"] == "news"
    assert body["ai_style"] == "normal"
    assert body["notification_method"] == "telegram"
    assert body["config"]["source"] == "lingowhale_daily"
    assert body["config"]["lingowhale_limit"] == 3
    assert body["config"]["include_detail"] is True
    assert 12345 not in tp._subscribe_sessions


@pytest.mark.asyncio
async def test_tg_lingowhale_subscribe_full_flow():
    """完整 TG /subscribe 流程: 名称→类型(3)→风格(2)→通知(1)→lingowhale 期数(0)→创建"""
    from app.services.telegram_polling import TelegramPolling

    tp = TelegramPolling.__new__(TelegramPolling)
    tp.bot_token = ""
    tp._session = None
    tp._subscribe_sessions = {}
    tp._list_callbacks = {}
    tp._undo_callbacks = {}
    tp._user_states = {}
    tp._offset = 0
    tp._last_seen_ts = {}

    sent_texts = []
    tp._send_text = AsyncMock(side_effect=lambda cid, t: sent_texts.append(t))
    captured = {}
    async def fake_call_api(method, path, body=None):
        captured.setdefault("calls", []).append((method, path, body))
        return {"id": "fake-flow-id"}
    tp._call_api = fake_call_api

    await tp._cmd_subscribe(chat_id=99999, args=[])
    assert 99999 in tp._subscribe_sessions
    assert tp._subscribe_sessions[99999]["step"] == "ask_name"

    transitions = []
    for user_input in ["我的语鲸日报", "3", "2", "1", "0"]:
        await tp._handle_subscribe_conversation(chat_id=99999, text=user_input)
        transitions.append((user_input, tp._subscribe_sessions.get(99999, {}).get("step", "?")))

    # "0" 选择 lingowhale_limit 后进入 ask_schedule，选 1=手动触发
    assert tp._subscribe_sessions.get(99999, {}).get("step") == "ask_schedule"
    await tp._handle_subscribe_conversation(chat_id=99999, text="1")

    assert 99999 not in tp._subscribe_sessions
    assert len(captured["calls"]) == 1
    method, path, body = captured["calls"][0]
    assert method == "POST"
    assert path == "/api/v1/subscriptions/"
    assert body["type"] == "news"
    assert body["config"]["source"] == "lingowhale_daily"
    assert body["ai_style"] == "concise"
    assert body["notification_method"] == "telegram"
    assert body["config"]["lingowhale_limit"] == 0
    assert body["config"]["include_detail"] is True


@pytest.mark.asyncio
async def test_tg_ask_type_rejects_unknown_but_accepts_lingowhale():
    """ask_type 步骤: 'lingowhale' 接受并进入 ask_style, 'foo' 拒绝"""
    from app.services.telegram_polling import TelegramPolling

    tp = TelegramPolling.__new__(TelegramPolling)
    tp.bot_token = ""
    tp._session = None
    tp._subscribe_sessions = {123: {"step": "ask_type", "data": {"name": "x"}}}
    tp._list_callbacks = {}
    tp._undo_callbacks = {}
    tp._user_states = {}
    tp._offset = 0
    tp._last_seen_ts = {}

    sent = []
    tp._send_text = AsyncMock(side_effect=lambda cid, t: sent.append(t))

    await tp._handle_subscribe_conversation(chat_id=123, text="foo")
    assert tp._subscribe_sessions[123]["step"] == "ask_type"
    assert any("无效" in t for t in sent)

    await tp._handle_subscribe_conversation(chat_id=123, text="lingowhale")
    assert tp._subscribe_sessions[123]["step"] == "ask_style"
    assert tp._subscribe_sessions[123]["data"]["type"] == "lingowhale"


@pytest.mark.asyncio
async def test_ai_service_fallback_distinguishes_folo_and_news():
    """_fallback_content 仅区分 folo 与 news（语鲸已自带内容不再走 AI）"""
    from app.services.ai_service import AIService

    ai = AIService()

    ctx_folo = {
        "type": "folo",
        "data": {"items": [{"title": "推荐一", "summary": "..."}]},
    }
    result = await ai._fallback_content(ctx_folo)
    assert result["success"] is True
    assert "今日精选" in result["content"]
    assert result["type"] == "folo"

    ctx_news = {
        "type": "news",
        "data": {"items": [{"title": "热点一", "summary": "..."}]},
    }
    result_news = await ai._fallback_content(ctx_news)
    assert "今日热点" in result_news["content"]
    assert result_news["type"] == "news"


@pytest.mark.asyncio
async def test_lingowhale_subscription_sets_skip_ai():
    """_process_lingowhale_daily 应在 result.data 中直接填好 ai_summary 并设 skip_ai=True"""
    from app.services.subscription_service import SubscriptionService
    from unittest.mock import AsyncMock, patch

    svc = SubscriptionService()

    fake_items = [
        {
            "title": "06-02 日报已读", "summary": "导语+主题分布+文章列表", "daily_id": "abc",
            "theme_groups": [
                {"theme": "AI前沿动态", "entries": [
                    {"title": "Anthropic呼吁暂停先进AI研发", "source": "IT之家", "content": "Anthropic认为其模型或脱离人类控制。", "image": ""},
                ]},
                {"theme": "经济与民生", "entries": [
                    {"title": "医保跨省共济", "source": "IT之家", "content": "医保个人账户实现跨省共济。", "image": ""},
                ]},
            ],
        },
        {
            "title": "06-01 日报已读", "summary": "导语二", "daily_id": "def",
            "theme_groups": [
                {"theme": "AI前沿动态", "entries": [
                    {"title": "另一期新闻", "source": "X", "content": "另一期内容。", "image": ""},
                ]},
            ],
        },
    ]
    fake_fetch_result = {
        "success": True,
        "items": fake_items,
        "pages_fetched": 1,
        "has_more": False,
        "subscribe_count": 5,
    }

    with patch("app.services.subscription_service.fetch_lingowhale_daily_all",
               new=AsyncMock(return_value=fake_fetch_result)):
        result = await svc._process_lingowhale_daily({
            "id": "sub-001",
            "name": "我的语鲸",
            "config": {"lingowhale_limit": 1, "include_detail": True, "lingowhale_use_ai": False},
        })

    assert result["success"] is True
    assert result["needs_notification"] is True
    data = result["data"]
    assert data["skip_ai"] is True
    assert data["total"] == 1
    assert "AI前沿动态" in data["ai_summary"], "ai_summary 应按主题分类"
    assert "Anthropic呼吁暂停先进AI研发" in data["ai_summary"], "应包含第一期第一条新闻标题"
    assert "医保跨省共济" in data["ai_summary"], "应包含第一期第二主题的标题"
    assert data["ai_summary"] == data["summary"]
    assert "另一期新闻" not in data["ai_summary"], "limit=1 应只取第一期"


@pytest.mark.asyncio
async def test_lingowhale_subscription_empty_items_renders_fallback():
    """_process_lingowhale_daily items 为空时 ai_summary 用默认文案"""
    from app.services.subscription_service import SubscriptionService
    from unittest.mock import AsyncMock, patch

    svc = SubscriptionService()

    with patch("app.services.subscription_service.fetch_lingowhale_daily_all",
               new=AsyncMock(return_value={"success": True, "items": [], "pages_fetched": 0, "has_more": False, "subscribe_count": 0})):
        result = await svc._process_lingowhale_daily({
            "id": "sub-002",
            "name": "我的语鲸",
            "config": {"lingowhale_limit": 0, "lingowhale_use_ai": False},
        })

    assert result["success"] is True
    assert result["data"]["skip_ai"] is True
    assert "今日暂无专属日报" in result["data"]["ai_summary"]


@pytest.mark.asyncio
async def test_lingowhale_subscription_handles_fetch_failure():
    """_process_lingowhale_daily 抓取失败时返回 success=False 不发通知"""
    from app.services.subscription_service import SubscriptionService
    from unittest.mock import AsyncMock, patch

    svc = SubscriptionService()

    with patch("app.services.subscription_service.fetch_lingowhale_daily_all",
               new=AsyncMock(return_value={"success": False, "error": "10010 token expired"})):
        result = await svc._process_lingowhale_daily({
            "id": "sub-003",
            "name": "我的语鲸",
            "config": {"lingowhale_limit": 1},
        })

    assert result["success"] is False
    assert result["needs_notification"] is False
    assert "10010" in result["error"]


@pytest.mark.asyncio
async def test_lingowhale_subscription_default_uses_ai():
    """默认 lingowhale_use_ai=True：不预设 ai_summary、不设 skip_ai，让本地 AI 跑"""
    from app.services.subscription_service import SubscriptionService
    from unittest.mock import AsyncMock, patch

    svc = SubscriptionService()
    fake_items = [
        {"title": "06-02 日报", "summary": "导语+主题分布+文章列表", "daily_id": "abc"},
    ]
    with patch("app.services.subscription_service.fetch_lingowhale_daily_all",
               new=AsyncMock(return_value={"success": True, "items": fake_items, "pages_fetched": 1, "has_more": False, "subscribe_count": 1})):
        result = await svc._process_lingowhale_daily({
            "id": "sub-ai-1",
            "name": "我的语鲸",
            "config": {"lingowhale_limit": 1, "include_detail": True},
        })

    assert result["success"] is True
    data = result["data"]
    assert "skip_ai" not in data, "默认应让本地 AI 跑，不设 skip_ai"
    assert "ai_summary" not in data, "默认不应预填 ai_summary"
    assert "summary" not in data, "默认不应预填 summary"
    assert data["items"] == fake_items, "items 原样透传给 AI/Telegraph"


@pytest.mark.asyncio
async def test_lingowhale_subscription_explicit_use_ai_skips_skip_ai():
    """显式 lingowhale_use_ai=True 同默认：不设 skip_ai"""
    from app.services.subscription_service import SubscriptionService
    from unittest.mock import AsyncMock, patch

    svc = SubscriptionService()
    with patch("app.services.subscription_service.fetch_lingowhale_daily_all",
               new=AsyncMock(return_value={"success": True, "items": [], "pages_fetched": 0, "has_more": False, "subscribe_count": 0})):
        result = await svc._process_lingowhale_daily({
            "id": "sub-ai-2",
            "name": "我的语鲸",
            "config": {"lingowhale_limit": 0, "lingowhale_use_ai": True},
        })

    assert result["success"] is True
    assert "skip_ai" not in result["data"]


@pytest.mark.asyncio
async def test_lingowhale_subscription_truncates_item_summary():
    """items 每条 summary 截短到 per_item_summary_max（默认 200）"""
    from app.services.subscription_service import SubscriptionService
    from unittest.mock import AsyncMock, patch

    svc = SubscriptionService()
    long_summary = "导语" + ("长内容" * 200)  # ~600 字符
    fake_items = [
        {"title": "06-02 日报", "summary": long_summary, "daily_id": "abc"},
        {"title": "短条目", "summary": "短", "daily_id": "def"},
    ]
    with patch("app.services.subscription_service.fetch_lingowhale_daily_all",
               new=AsyncMock(return_value={"success": True, "items": fake_items, "pages_fetched": 1, "has_more": False, "subscribe_count": 2})):
        result = await svc._process_lingowhale_daily({
            "id": "sub-trunc",
            "name": "我的语鲸",
            "config": {"lingowhale_limit": 0, "include_detail": True},
        })

    data = result["data"]
    first_summary = data["items"][0]["summary"]
    assert len(first_summary) <= 203, f"应截到 ~200 字符（+3 个...），实际 {len(first_summary)}"
    assert first_summary.endswith("..."), "截断后应加 ... 后缀"
    assert data["items"][1]["summary"] == "短", "未超长不应被截"


@pytest.mark.asyncio
async def test_lingowhale_subscription_custom_per_item_summary_max():
    """自定义 lingowhale_item_summary_max 生效"""
    from app.services.subscription_service import SubscriptionService
    from unittest.mock import AsyncMock, patch

    svc = SubscriptionService()
    fake_items = [{"title": "t", "summary": "a" * 100, "daily_id": "x"}]
    with patch("app.services.subscription_service.fetch_lingowhale_daily_all",
               new=AsyncMock(return_value={"success": True, "items": fake_items, "pages_fetched": 1, "has_more": False, "subscribe_count": 1})):
        result = await svc._process_lingowhale_daily({
            "id": "sub-custom",
            "name": "我的语鲸",
            "config": {"lingowhale_limit": 0, "lingowhale_item_summary_max": 50},
        })

    data = result["data"]
    assert len(data["items"][0]["summary"]) == 53, "50 + 3 个... 应为 53"
    assert data["items"][0]["summary"] == "a" * 50 + "..."


@pytest.mark.asyncio
async def test_lingowhale_subscription_truncates_long_title():
    """title 超过 80 字符时也截短"""
    from app.services.subscription_service import SubscriptionService
    from unittest.mock import AsyncMock, patch

    svc = SubscriptionService()
    long_title = "超长标题" * 30  # 120 字符
    fake_items = [{"title": long_title, "summary": "s", "daily_id": "x"}]
    with patch("app.services.subscription_service.fetch_lingowhale_daily_all",
               new=AsyncMock(return_value={"success": True, "items": fake_items, "pages_fetched": 1, "has_more": False, "subscribe_count": 1})):
        result = await svc._process_lingowhale_daily({
            "id": "sub-title",
            "name": "我的语鲸",
            "config": {"lingowhale_limit": 0},
        })

    data = result["data"]
    assert len(data["items"][0]["title"]) == 83, "80 + 3 个... 应为 83"
    assert data["items"][0]["title"] == "超长标题" * 20 + "..."
