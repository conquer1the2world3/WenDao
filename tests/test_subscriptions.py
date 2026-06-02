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
    """Regression: stale subs with unknown type (e.g. 'lingowhale') must not 500 the whole list."""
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
        "name": "Stale Lingowhale",
        "type": "lingowhale",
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
        "name": "Stale",
        "type": "lingowhale",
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
