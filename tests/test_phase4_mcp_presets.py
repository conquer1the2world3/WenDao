"""Phase 4 unit tests: curated presets, REST preset endpoints, native MCP service, and Telegram preset shortcut."""

from __future__ import annotations

from typing import Any, Dict, List
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from fastapi.testclient import TestClient

from app.mcp.errors import (
    ERR_AMBIGUOUS,
    ERR_API_ERROR,
    ERR_INVALID_ARGS,
    ERR_NOT_FOUND,
)
from app.mcp.service import SubscriptionMcpService
from app.services.presets import (
    _term_in_query,
    build_subscription_body_from_preset,
    get_preset,
    list_presets,
    match_presets,
)


# ---------------------------------------------------------------------------
# 1. Presets & Multilingual Tag Aliases
# ---------------------------------------------------------------------------


def test_presets_catalog_and_lookup():
    presets = list_presets()
    assert len(presets) >= 7
    ids = {p["id"] for p in presets}
    assert {"zhihu-hot", "lingowhale-daily", "hackernews-top", "ai-arxiv-daily", "folo-podcast-en"} <= ids
    assert get_preset("zhihu-hot")["subscription"]["type"] == "news"
    assert get_preset("nonexistent") is None


def test_short_ascii_word_boundary_no_false_match():
    # "ai" must match "ai papers" / "ai, tech", NOT "daily" or "email"
    assert _term_in_query("ai", "ai papers") is True
    assert _term_in_query("ai", "daily digest") is False
    assert _term_in_query("ai", "email newsletter") is False
    assert _term_in_query("hn", "hn frontpage") is True
    assert _term_in_query("hn", "technology") is False


def test_match_presets_multilingual_aliases():
    ai_matches = match_presets("大模型 agent", limit=3)
    assert ai_matches
    assert ai_matches[0]["id"] == "ai-arxiv-daily"
    assert ai_matches[0]["match_score"] > 0

    pod_matches = match_presets("english podcast", limit=3)
    assert pod_matches
    assert pod_matches[0]["id"] == "folo-podcast-en"

    # Empty query returns default list capped by limit
    all_capped = match_presets("", limit=4)
    assert len(all_capped) == 4


def test_build_subscription_body_from_preset_overrides():
    body = build_subscription_body_from_preset(
        "hackernews-top",
        name="我的 HN",
        cron_expression="0 8 * * *",
        ai_style="detailed",
        config_overrides={"score_threshold": 8.0, "max_items": 3},
    )
    assert body is not None
    assert body["name"] == "我的 HN"
    assert body["cron_expression"] == "0 8 * * *"
    assert body["ai_style"] == "detailed"
    assert body["config"]["score_threshold"] == 8.0
    assert body["config"]["max_items"] == 3
    # Untouched preset config keys preserved
    assert body["config"]["feed_url"] == "https://hnrss.org/frontpage"
    assert build_subscription_body_from_preset("does-not-exist") is None


# ---------------------------------------------------------------------------
# 2. Preset REST Endpoints
# ---------------------------------------------------------------------------


def test_preset_rest_endpoints():
    from app.api.auth import require_api_key
    from app.main import app

    app.dependency_overrides[require_api_key] = lambda: None
    try:
        with (
            patch("app.api.subscriptions.redis_client") as mock_redis,
            patch("app.api.subscriptions.subscription_service") as mock_svc,
        ):
            mock_redis.save_subscription_data = AsyncMock()
            mock_redis.save_cron_subscription = AsyncMock()
            mock_svc.create_subscription = AsyncMock(return_value={"success": True})

            client = TestClient(app)
            r_all = client.get("/api/v1/subscriptions/presets")
            assert r_all.status_code == 200
            data_all = r_all.json()
            assert data_all["total"] >= 7

            r_q = client.get("/api/v1/subscriptions/presets", params={"q": "播客", "limit": 2})
            assert r_q.status_code == 200
            assert r_q.json()["items"][0]["id"] == "folo-podcast-en"

            r_create = client.post(
                "/api/v1/subscriptions/from-preset",
                json={
                    "preset_id": "zhihu-hot",
                    "name": "知乎晚报",
                    "config_overrides": {"score_threshold": 7.5},
                },
            )
            assert r_create.status_code == 201
            created = r_create.json()
            assert created["name"] == "知乎晚报"
            assert created["config"]["score_threshold"] == 7.5
            assert created["config"]["source"] == "zhihu_hotlist"

            r_404 = client.post(
                "/api/v1/subscriptions/from-preset",
                json={"preset_id": "unknown-preset"},
            )
            assert r_404.status_code == 404
    finally:
        app.dependency_overrides.clear()


# ---------------------------------------------------------------------------
# 3. Native MCP Service Layer (SubscriptionMcpService)
# ---------------------------------------------------------------------------


def _make_mock_service(handler) -> SubscriptionMcpService:
    transport = httpx.MockTransport(handler)
    return SubscriptionMcpService(
        base_url="http://127.0.0.1:8000",
        api_key="test-key",
        client_factory=lambda: httpx.AsyncClient(
            transport=transport,
            base_url="http://127.0.0.1:8000",
        ),
    )


@pytest.mark.asyncio
async def test_mcp_service_subscription_crud_and_config_merge():
    subs_db: Dict[str, Dict[str, Any]] = {
        "11111111-aaaa-bbbb-cccc-000000000001": {
            "id": "11111111-aaaa-bbbb-cccc-000000000001",
            "name": "知乎热榜精选",
            "type": "news",
            "status": "active",
            "ai_style": "normal",
            "cron_expression": "0 9 * * *",
            "config": {"source": "zhihu_hotlist", "score_threshold": 7.0, "old_flag": True},
        },
        "22222222-aaaa-bbbb-cccc-000000000002": {
            "id": "22222222-aaaa-bbbb-cccc-000000000002",
            "name": "Hacker News 精选",
            "type": "rss",
            "status": "failed",
            "ai_style": "concise",
            "config": {"feed_url": "https://hnrss.org/frontpage"},
        },
    }
    captured_headers: List[Dict[str, str]] = []
    captured_put_body: Dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured_headers.append(dict(request.headers))
        path = request.url.path
        if request.method == "GET" and path == "/api/v1/subscriptions/":
            return httpx.Response(200, json={"total": len(subs_db), "page": 1, "page_size": 100, "items": list(subs_db.values())})
        if request.method == "GET" and path.endswith("/status"):
            sid = path.split("/")[-2]
            return httpx.Response(200, json={"subscription_id": sid, "status": {"status": subs_db[sid]["status"]}})
        if request.method == "GET" and path.startswith("/api/v1/subscriptions/"):
            sid = path.split("/")[-1]
            if sid in subs_db:
                return httpx.Response(200, json=subs_db[sid])
            return httpx.Response(404, json={"detail": "not found"})
        if request.method == "PUT" and path.startswith("/api/v1/subscriptions/"):
            import json as _json
            sid = path.split("/")[-1]
            body = _json.loads(request.content.decode("utf-8"))
            captured_put_body.update(body)
            updated = dict(subs_db[sid])
            updated.update(body)
            subs_db[sid] = updated
            return httpx.Response(200, json=updated)
        if request.method == "POST" and path.endswith("/trigger"):
            sid = path.split("/")[-2]
            return httpx.Response(200, json={"message": "triggered", "subscription_id": sid})
        if request.method == "POST" and path.endswith("/retry"):
            sid = path.split("/")[-2]
            return httpx.Response(200, json={"message": "retried", "subscription_id": sid})
        if request.method == "DELETE" and path.startswith("/api/v1/subscriptions/"):
            sid = path.split("/")[-1]
            subs_db.pop(sid, None)
            return httpx.Response(204)
        return httpx.Response(404, json={"detail": f"unhandled {request.method} {path}"})

    svc = _make_mock_service(handler)

    # 1. Fuzzy lookup by Chinese substring + runtime_status attachment + X-API-Key header
    res_get = await svc.get_subscription("知乎")
    assert res_get["ok"] is True
    assert res_get["data"]["id"].startswith("11111111")
    assert res_get["data"]["runtime_status"]["status"] == "active"
    assert any(h.get("x-api-key") == "test-key" for h in captured_headers)

    # 2. Ambiguous substring ("精选" matches both) -> ERR_AMBIGUOUS with candidates
    res_amb = await svc.get_subscription("精选")
    assert res_amb["ok"] is False
    assert res_amb["error"]["code"] == ERR_AMBIGUOUS
    assert len(res_amb["error"]["details"]["candidates"]) == 2

    # 3. Config merge + delete preserves untouched keys
    res_upd = await svc.update_subscription_config(
        "11111111",
        config_updates={"score_threshold": 7.8, "max_items": 5},
        config_deletes=["old_flag"],
        ai_style="detailed",
    )
    assert res_upd["ok"] is True
    assert captured_put_body["config"] == {
        "source": "zhihu_hotlist",
        "score_threshold": 7.8,
        "max_items": 5,
    }
    assert captured_put_body["ai_style"] == "detailed"
    assert res_upd["data"]["changed"]["config_deleted_keys"] == ["old_flag"]

    # 4. Trigger & retry by name/prefix
    res_tr = await svc.trigger_subscription("Hacker News")
    assert res_tr["ok"] is True
    assert res_tr["data"]["name"] == "Hacker News 精选"

    res_rt = await svc.retry_subscription("22222222")
    assert res_rt["ok"] is True

    # 5. Delete
    res_del = await svc.delete_subscription("22222222")
    assert res_del["ok"] is True
    assert res_del["data"]["deleted"] is True

    # 6. Metrics recorded both successes and structured error
    metrics = svc.get_metrics()["data"]
    assert metrics["tool_calls_total"] == 6
    assert metrics["tool_errors_by_code"][ERR_AMBIGUOUS] == 1


@pytest.mark.asyncio
async def test_mcp_service_rag_detailed_status_runs_and_presets():
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/v1/rag/query":
            return httpx.Response(
                200,
                json={
                    "answer": "最近大模型领域发布了 Qwen4。",
                    "sources": [{"source": "AI 前沿论文", "score": 0.91}],
                    "tokens_used": 420,
                },
            )
        if path == "/api/v1/health/detailed":
            return httpx.Response(
                200,
                json={
                    "status": "healthy",
                    "ai_usage": {"total_calls": 18, "total_tokens": 12345},
                    "redis": {"status": "connected"},
                },
            )
        if path == "/api/v1/rag/status":
            return httpx.Response(200, json={"initialized": True, "index_size": 301})
        if path == "/api/v1/subscriptions/":
            return httpx.Response(
                200,
                json={
                    "total": 2,
                    "items": [
                        {"id": "sub-1", "name": "知乎热榜", "status": "active"},
                        {"id": "sub-2", "name": "HN", "status": "failed"},
                    ],
                },
            )
        if path == "/api/v1/runs/":
            return httpx.Response(200, json={"total": 1, "items": [{"run_id": "run-abc", "subscription_id": "sub-1"}]})
        if path == "/api/v1/runs/run-abc/stage/scored":
            return httpx.Response(200, json={"run_id": "run-abc", "stage": "scored", "data": [{"title": "T1", "score": 8.5}]})
        if path == "/api/v1/subscriptions/presets":
            return httpx.Response(200, json={"total": 1, "items": [{"id": "ai-arxiv-daily", "name": "AI 前沿论文"}]})
        if path == "/api/v1/history/":
            return httpx.Response(200, json={"total": 1, "page": 1, "page_size": 10, "items": [{"id": "h1", "source": "知乎热榜"}]})
        return httpx.Response(404, json={"detail": "missing"})

    svc = _make_mock_service(handler)

    # RAG returns actual backend schema (answer + sources + tokens_used)
    rag = await svc.rag_query("Qwen4 有什么进展")
    assert rag["ok"] is True
    assert "Qwen4" in rag["data"]["answer"]
    assert rag["data"]["tokens_used"] == 420
    assert len(rag["data"]["sources"]) == 1

    # Detailed status combines /health/detailed (with ai_usage) + /rag/status + subscription counts
    st = await svc.get_system_status("detailed")
    assert st["ok"] is True
    assert st["data"]["health"]["ai_usage"]["total_tokens"] == 12345
    assert st["data"]["rag"]["index_size"] == 301
    assert st["data"]["subscriptions_summary"]["by_status"] == {"active": 1, "failed": 1}

    # Invalid detail_level returns ERR_INVALID_ARGS
    bad_st = await svc.get_system_status("ultra")
    assert bad_st["ok"] is False
    assert bad_st["error"]["code"] == ERR_INVALID_ARGS

    # Staged runs list & stage inspect
    runs = await svc.list_runs(limit=5, subscription_query="知乎")
    assert runs["ok"] is True
    assert runs["data"]["items"][0]["run_id"] == "run-abc"

    stage = await svc.get_run_stage("run-abc", "scored")
    assert stage["ok"] is True
    assert stage["data"]["data"][0]["score"] == 8.5

    bad_stage = await svc.get_run_stage("run-abc", "invalid_stage")
    assert bad_stage["ok"] is False
    assert bad_stage["error"]["code"] == ERR_INVALID_ARGS

    # Presets & history
    presets = await svc.match_presets("AI", limit=3)
    assert presets["ok"] is True
    assert presets["data"]["items"][0]["id"] == "ai-arxiv-daily"

    hist = await svc.get_history(subscription_query="知乎")
    assert hist["ok"] is True
    assert hist["data"]["items"][0]["id"] == "h1"

    # Server info
    info = svc.get_server_info()
    assert len(info["tools"]) == 16
    assert len(info["resources"]) == 4


@pytest.mark.asyncio
async def test_mcp_service_http_error_mapping():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/history/missing":
            return httpx.Response(404, json={"detail": "历史记录不存在"})
        return httpx.Response(500, json={"detail": "boom"})

    svc = _make_mock_service(handler)
    r404 = await svc.get_history_detail("missing")
    assert r404["ok"] is False
    assert r404["error"]["code"] == ERR_NOT_FOUND
    assert r404["error"]["status_code"] == 404

    r500 = await svc.list_subscriptions()
    assert r500["ok"] is False
    assert r500["error"]["code"] == ERR_API_ERROR
    assert r500["error"]["status_code"] == 500


def test_mcp_service_resolves_api_keys_env_formats(monkeypatch):
    from app.mcp.service import _resolve_default_api_key

    monkeypatch.delenv("SUBSCRIPTION_API_KEY", raising=False)
    monkeypatch.delenv("API_KEY", raising=False)
    monkeypatch.setenv("API_KEYS", '["key-json-1", "key-json-2"]')
    assert _resolve_default_api_key() == "key-json-1"

    monkeypatch.setenv("API_KEYS", "key-csv-1, key-csv-2")
    assert _resolve_default_api_key() == "key-csv-1"

    monkeypatch.setenv("SUBSCRIPTION_API_KEY", "explicit-override")
    assert _resolve_default_api_key() == "explicit-override"


# ---------------------------------------------------------------------------
# 4. Telegram Bot Preset Shortcut
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_telegram_preset_picker_and_one_tap_create():
    from app.services.telegram_polling import TelegramPolling

    poller = TelegramPolling()
    poller._answer_callback = AsyncMock()
    poller._edit_with_keyboard = AsyncMock()
    poller._edit_message = AsyncMock()

    async def fake_api(method: str, path: str, body=None):
        if method == "GET" and path.startswith("/api/v1/subscriptions/presets"):
            return {"total": len(list_presets()), "items": list_presets()}
        if method == "POST" and path == "/api/v1/subscriptions/from-preset":
            return {
                "id": "aaaaaaaa-1111-2222-3333-444444444444",
                "name": "知乎热榜精选",
                "type": "news",
                "cron_expression": "0 9,18 * * *",
            }
        return {}

    poller._call_api = AsyncMock(side_effect=fake_api)

    # Main menu exposes nav:presets
    _, menu_markup = poller._render_main_menu()
    flat_cbs = [btn["callback_data"] for row in menu_markup["inline_keyboard"] for btn in row]
    assert "nav:presets" in flat_cbs

    # Clicking nav:presets renders preset buttons with short callback_data <= 64 bytes
    await poller._handle_nav_action("cq-1", 12345, 99, "presets")
    poller._edit_with_keyboard.assert_awaited_once()
    _, _, picker_text, picker_markup = poller._edit_with_keyboard.call_args[0]
    assert "精选订阅预设" in picker_text
    assert "0 9,18 * * *" in picker_text
    preset_cbs = [btn["callback_data"] for row in picker_markup["inline_keyboard"] for btn in row]
    assert "pre:zhihu-hot" in preset_cbs
    assert all(len(cb.encode("utf-8")) <= 64 for cb in preset_cbs)

    # Clicking pre:zhihu-hot creates subscription and renders quick action buttons
    poller._edit_with_keyboard.reset_mock()
    await poller._handle_preset_create("cq-2", 12345, 99, "zhihu-hot")
    poller._edit_with_keyboard.assert_awaited_once()
    _, _, created_text, created_markup = poller._edit_with_keyboard.call_args[0]
    assert "已从预设创建订阅" in created_text
    assert "知乎热榜精选" in created_text
    created_cbs = [btn["callback_data"] for row in created_markup["inline_keyboard"] for btn in row]
    assert "act:tr:aaaaaaaa-1111-2222-3333-444444444444" in created_cbs
    assert "cfgs:aaaaaaaa-1111-2222-3333-444444444444" in created_cbs
