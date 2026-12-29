"""语鲸 (Lingowhale) Token 自动续期单元测试与回归测试"""
import asyncio
import base64
import json
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.main import app


def _make_jwt(exp: int, uid: str = "u-123", pid: str = "p-456") -> str:
    header = base64.urlsafe_b64encode(json.dumps({"alg": "HS256", "typ": "JWT"}).encode()).decode().rstrip("=")
    payload = base64.urlsafe_b64encode(
        json.dumps({"Uid": uid, "Pid": pid, "exp": exp}).encode()
    ).decode().rstrip("=")
    return f"{header}.{payload}.sig"


def _mock_aiohttp_session(responses: list):
    """构造可按序返回响应的 mock aiohttp session（用于 async with _create_session() as session）。"""
    idx = {"i": 0}

    class _MockResp:
        def __init__(self, status: int, body: dict):
            self.status = status
            self._text = json.dumps(body)

        async def text(self):
            return self._text

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

    class _MockSession:
        def post(self, *args, **kwargs):
            i = min(idx["i"], len(responses) - 1)
            idx["i"] += 1
            st, body = responses[i]
            return _MockResp(st, body)

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

    return _MockSession


@pytest.fixture
def isolated_lingowhale_env(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("APP_NAME=test\n", encoding="utf-8")
    now = int(time.time())
    monkeypatch.setattr(settings, "LINGOWHALE_AUTO_REFRESH", True)
    monkeypatch.setattr(settings, "LINGOWHALE_REFRESH_THRESHOLD_DAYS", 3)
    monkeypatch.setattr(settings, "LINGOWHALE_USER_ID", "u-old")
    monkeypatch.setattr(settings, "LINGOWHALE_B_ID", "b-old")
    monkeypatch.setattr(settings, "LINGOWHALE_TOKEN", _make_jwt(now - 100, uid="u-old", pid="p-old"))
    monkeypatch.setattr(settings, "LINGOWHALE_AUTH_TOKEN", _make_jwt(now + 20 * 86400, uid="u-old", pid="p-old"))
    return now


def test_proactive_refresh_conditions(monkeypatch, isolated_lingowhale_env):
    from app.services.content_fetcher import (
        _can_auto_refresh_lingowhale,
        _should_proactively_refresh_lingowhale,
    )

    now = isolated_lingowhale_env
    # access-token expired + auth-token valid -> should proactively refresh
    assert _can_auto_refresh_lingowhale() is True
    assert _should_proactively_refresh_lingowhale() is True

    # both tokens fresh (> 3 days) -> no proactive refresh
    monkeypatch.setattr(settings, "LINGOWHALE_TOKEN", _make_jwt(now + 10 * 86400))
    assert _should_proactively_refresh_lingowhale() is False

    # auth-token near expiry (< 3 days) -> proactive refresh even if access-token still has 10d
    monkeypatch.setattr(settings, "LINGOWHALE_AUTH_TOKEN", _make_jwt(now + 2 * 86400))
    assert _should_proactively_refresh_lingowhale() is True

    # non-JWT test token -> guard skips proactive refresh
    monkeypatch.setattr(settings, "LINGOWHALE_AUTH_TOKEN", _make_jwt(now + 20 * 86400))
    monkeypatch.setattr(settings, "LINGOWHALE_TOKEN", "dummy-test-token")
    assert _should_proactively_refresh_lingowhale() is False

    # expired auth-token -> cannot auto refresh
    monkeypatch.setattr(settings, "LINGOWHALE_AUTH_TOKEN", _make_jwt(now - 10))
    assert _can_auto_refresh_lingowhale() is False
    assert _should_proactively_refresh_lingowhale() is False


@pytest.mark.asyncio
async def test_refresh_lingowhale_tokens_updates_and_persists_and_dedups(isolated_lingowhale_env, tmp_path):
    from app.services.content_fetcher import refresh_lingowhale_tokens

    now = isolated_lingowhale_env
    new_at = _make_jwt(now + 14 * 86400, uid="u-new", pid="p-new")
    new_auth = _make_jwt(now + 30 * 86400, uid="u-new", pid="p-new")

    call_count = {"n": 0}

    class _CountingSession:
        def post(self, *args, **kwargs):
            call_count["n"] += 1

            class _Resp:
                status = 200

                async def text(self):
                    await asyncio.sleep(0.02)
                    return json.dumps({
                        "code": 0,
                        "msg": "success",
                        "data": {
                            "access_token": new_at,
                            "auth_token": new_auth,
                            "b_id": "b-new-32hex",
                            "uid": "p-new",
                        },
                    })

                async def __aenter__(self):
                    return self

                async def __aexit__(self, *a):
                    return False

            return _Resp()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    with patch("app.services.content_fetcher._create_session", side_effect=lambda **kw: _CountingSession()):
        res1, res2, res3 = await asyncio.gather(
            refresh_lingowhale_tokens(persist=True, force=True),
            refresh_lingowhale_tokens(persist=True, force=True),
            refresh_lingowhale_tokens(persist=True, force=True),
        )

    assert call_count["n"] == 1
    assert all(r["success"] for r in (res1, res2, res3))
    assert settings.LINGOWHALE_TOKEN == new_at
    assert settings.LINGOWHALE_AUTH_TOKEN == new_auth
    assert settings.LINGOWHALE_B_ID == "b-new-32hex"
    assert settings.LINGOWHALE_USER_ID == "u-new"

    env_text = (tmp_path / ".env").read_text(encoding="utf-8")
    assert f"LINGOWHALE_TOKEN={new_at}" in env_text
    assert f"LINGOWHALE_AUTH_TOKEN={new_auth}" in env_text
    assert "LINGOWHALE_B_ID=b-new-32hex" in env_text


@pytest.mark.asyncio
async def test_fetch_lingowhale_daily_retries_once_on_10010(monkeypatch, isolated_lingowhale_env):
    from app.services.content_fetcher import fetch_lingowhale_daily

    now = isolated_lingowhale_env
    # Pretend local access-token still looks valid (so proactive refresh skips),
    # then server rejects with code=10010, triggering reactive auto-refresh + single retry.
    monkeypatch.setattr(settings, "LINGOWHALE_TOKEN", _make_jwt(now + 10 * 86400, uid="u-old", pid="p-old"))
    new_at = _make_jwt(now + 14 * 86400, uid="u-old", pid="p-new")
    new_auth = _make_jwt(now + 30 * 86400, uid="u-old", pid="p-new")

    mock_session_cls = _mock_aiohttp_session([
        (200, {"code": 10010, "msg": "login id token failure", "data": None}),
        (200, {"code": 0, "msg": "success", "data": {"access_token": new_at, "auth_token": new_auth, "b_id": "b-refreshed"}}),
        (200, {"code": 0, "msg": "success", "data": {"daily_list": [{"daily_id": "d1", "title": "今日日报"}], "has_more": False, "subscribe_count": 3}}),
    ])

    with patch("app.services.content_fetcher._create_session", side_effect=lambda **kw: mock_session_cls()):
        res = await fetch_lingowhale_daily(limit=5)

    assert res["success"] is True
    assert res["count"] == 1
    assert res["items"][0]["daily_id"] == "d1"
    assert settings.LINGOWHALE_TOKEN == new_at


@pytest.mark.asyncio
async def test_scheduler_check_lingowhale_token_auto_heals_without_warning(monkeypatch, isolated_lingowhale_env):
    from app.core.scheduler import Scheduler

    now = isolated_lingowhale_env
    new_at = _make_jwt(now + 14 * 86400, uid="u-old", pid="p-new")
    new_auth = _make_jwt(now + 30 * 86400, uid="u-old", pid="p-new")
    mock_session_cls = _mock_aiohttp_session([
        (200, {"code": 0, "msg": "success", "data": {"access_token": new_at, "auth_token": new_auth, "b_id": "b-healed"}}),
    ])

    sched = Scheduler()
    warn_mock = AsyncMock()
    monkeypatch.setattr(sched.notification_service, "send_token_expiration_warning", warn_mock)

    with patch("app.services.content_fetcher._create_session", side_effect=lambda **kw: mock_session_cls()):
        await sched.check_lingowhale_token()

    assert settings.LINGOWHALE_TOKEN == new_at
    warn_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_scheduler_warns_with_cooldown_when_auth_token_expired(monkeypatch, isolated_lingowhale_env):
    from app.core.scheduler import Scheduler

    now = isolated_lingowhale_env
    monkeypatch.setattr(settings, "LINGOWHALE_AUTH_TOKEN", _make_jwt(now - 50))

    sched = Scheduler()
    warn_mock = AsyncMock(return_value={"success": True})
    monkeypatch.setattr(sched.notification_service, "send_token_expiration_warning", warn_mock)

    await sched.check_lingowhale_token()
    await sched.check_lingowhale_token()

    assert warn_mock.await_count == 1
    assert "自动续期不可用或 auth-token 已失效" in warn_mock.call_args[0][0]


def test_lingowhale_status_and_refresh_endpoints(monkeypatch, isolated_lingowhale_env):
    now = isolated_lingowhale_env
    new_at = _make_jwt(now + 14 * 86400, uid="u-old", pid="p-new")
    new_auth = _make_jwt(now + 30 * 86400, uid="u-old", pid="p-new")
    mock_session_cls = _mock_aiohttp_session([
        (200, {"code": 0, "msg": "success", "data": {"access_token": new_at, "auth_token": new_auth, "b_id": "b-api"}}),
    ])

    client = TestClient(app)
    headers = {settings.API_KEY_HEADER: settings.API_KEYS[0]} if settings.API_KEYS else {}

    r_status = client.get("/api/v1/lingowhale/status", headers=headers)
    assert r_status.status_code == 200
    body = r_status.json()
    assert body["success"] is True
    assert body["can_auto_refresh"] is True
    assert body["access_token"]["expired"] is True

    with patch("app.services.content_fetcher._create_session", side_effect=lambda **kw: mock_session_cls()):
        r_refresh = client.post("/api/v1/lingowhale/refresh", json={"persist": True, "force": False}, headers=headers)
    assert r_refresh.status_code == 200
    rbody = r_refresh.json()
    assert rbody["success"] is True
    assert rbody["persisted"] is True
    assert rbody["expiration"]["access_token"]["expired"] is False
