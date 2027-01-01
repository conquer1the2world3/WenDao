"""Unit tests for Telegram Mini App initData authentication and /api/v1/auth/me."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from urllib.parse import urlencode

import pytest
from httpx import AsyncClient

from app.api.auth import TELEGRAM_INIT_DATA_HEADER, verify_telegram_init_data
from app.core.config import settings
from app.main import app


def _make_init_data(bot_token: str, user: dict, auth_date: int | None = None) -> str:
    params = {
        "auth_date": str(auth_date if auth_date is not None else int(time.time())),
        "query_id": "AAHdF6IQAAAAAN0XohDhrOrc",
        "user": json.dumps(user, separators=(",", ":")),
    }
    data_check_string = "\n".join(f"{k}={params[k]}" for k in sorted(params.keys()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    sig = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    params["hash"] = sig
    return urlencode(params)


class TestTelegramInitDataVerification:
    def test_valid_init_data_passes(self):
        token = "123456:TEST_BOT_TOKEN"
        init_data = _make_init_data(token, {"id": 99887766, "username": "alice", "first_name": "Alice"})
        user = verify_telegram_init_data(
            init_data,
            bot_token=token,
            allowed_user_ids={"99887766"},
        )
        assert user is not None
        assert user["id"] == 99887766
        assert user["username"] == "alice"

    def test_tampered_hash_rejected(self):
        token = "123456:TEST_BOT_TOKEN"
        init_data = _make_init_data(token, {"id": 99887766}) + "tamper"
        assert verify_telegram_init_data(init_data, bot_token=token, allowed_user_ids={"99887766"}) is None

    def test_unauthorized_user_id_rejected(self):
        token = "123456:TEST_BOT_TOKEN"
        init_data = _make_init_data(token, {"id": 11111111})
        assert verify_telegram_init_data(init_data, bot_token=token, allowed_user_ids={"99887766"}) is None

    def test_expired_auth_date_rejected(self):
        token = "123456:TEST_BOT_TOKEN"
        old_ts = int(time.time()) - 90000
        init_data = _make_init_data(token, {"id": 99887766}, auth_date=old_ts)
        assert verify_telegram_init_data(init_data, bot_token=token, allowed_user_ids={"99887766"}) is None


@pytest.mark.asyncio
async def test_auth_me_endpoint_with_api_key_and_tma(monkeypatch):
    monkeypatch.setattr(settings, "API_KEYS", ["secret-test-key"])
    monkeypatch.setattr(settings, "TELEGRAM_BOT_TOKEN", "123456:TEST_BOT_TOKEN")
    monkeypatch.setattr(settings, "TELEGRAM_CHAT_ID", "99887766")

    async with AsyncClient(app=app, base_url="http://test") as client:
        # Unauthenticated
        r0 = await client.get("/api/v1/auth/me")
        assert r0.status_code == 200
        assert r0.json()["authenticated"] is False

        # API key auth
        r1 = await client.get("/api/v1/auth/me", headers={settings.API_KEY_HEADER: "secret-test-key"})
        assert r1.status_code == 200
        assert r1.json()["authenticated"] is True
        assert r1.json()["auth_type"] == "api_key"

        # TMA initData auth
        init_data = _make_init_data("123456:TEST_BOT_TOKEN", {"id": 99887766, "first_name": "Boss"})
        r2 = await client.get("/api/v1/auth/me", headers={TELEGRAM_INIT_DATA_HEADER: init_data})
        assert r2.status_code == 200
        data = r2.json()
        assert data["authenticated"] is True
        assert data["auth_type"] == "tma"
        assert data["user"]["first_name"] == "Boss"
