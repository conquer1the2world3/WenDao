"""API authentication (X-API-Key, Telegram Mini App initData, reserved Bearer JWT) and error helpers."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from typing import Any, Dict, Optional, Set, Tuple
from urllib.parse import parse_qsl

from fastapi import APIRouter, HTTPException, Request, status

from app.core.config import settings

router = APIRouter()

TELEGRAM_INIT_DATA_HEADER = "X-Telegram-Init-Data"
TELEGRAM_INIT_DATA_MAX_AGE_SECONDS = 86400  # 24 hours


def api_error(
    status_code: int,
    code: str,
    detail: str,
    fields: Optional[Dict[str, Any]] = None,
) -> HTTPException:
    """Create a structured HTTPException matching API_V2_SPEC 1.3."""
    return HTTPException(
        status_code=status_code,
        detail={
            "code": code,
            "detail": detail,
            "fields": fields or {},
        },
    )


def _allowed_telegram_user_ids() -> Set[str]:
    allowed: Set[str] = set()
    if settings.TELEGRAM_CHAT_ID:
        allowed.add(str(settings.TELEGRAM_CHAT_ID).strip())
    extra = settings.TELEGRAM_ALLOWED_CHAT_IDS
    if isinstance(extra, str):
        for part in extra.split(","):
            part = part.strip()
            if part:
                allowed.add(part)
    elif isinstance(extra, (list, tuple, set)):
        for item in extra:
            s = str(item).strip()
            if s:
                allowed.add(s)
    return allowed


def verify_telegram_init_data(
    init_data: str,
    *,
    bot_token: Optional[str] = None,
    allowed_user_ids: Optional[Set[str]] = None,
    max_age_seconds: int = TELEGRAM_INIT_DATA_MAX_AGE_SECONDS,
    now_ts: Optional[int] = None,
) -> Optional[Dict[str, Any]]:
    """Validate Telegram Mini App WebApp.initData HMAC-SHA256 signature and allowlist.

    Returns parsed user dict on success, or None if invalid / unauthorized.
    Spec: https://core.telegram.org/bots/webapps#validating-data-received-via-the-mini-app
    """
    token = (bot_token if bot_token is not None else settings.TELEGRAM_BOT_TOKEN or "").strip()
    if not init_data or not token:
        return None

    try:
        pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=False)
    except Exception:
        return None

    data_map: Dict[str, str] = {}
    received_hash = ""
    for k, v in pairs:
        if k == "hash":
            received_hash = v
        else:
            data_map[k] = v

    if not received_hash or not data_map:
        return None

    # Check freshness of auth_date
    auth_date_raw = data_map.get("auth_date")
    if not auth_date_raw:
        return None
    try:
        auth_date = int(auth_date_raw)
    except ValueError:
        return None

    current_ts = int(time.time()) if now_ts is None else int(now_ts)
    if auth_date > current_ts + 300 or (current_ts - auth_date) > max_age_seconds:
        return None

    # Build data_check_string sorted alphabetically by key
    data_check_string = "\n".join(f"{k}={data_map[k]}" for k in sorted(data_map.keys()))
    secret_key = hmac.new(b"WebAppData", token.encode("utf-8"), hashlib.sha256).digest()
    expected_hash = hmac.new(
        secret_key, data_check_string.encode("utf-8"), hashlib.sha256
    ).hexdigest()

    if not hmac.compare_digest(expected_hash, received_hash.lower()):
        return None

    # Parse user JSON and enforce allowlist
    user_raw = data_map.get("user")
    if not user_raw:
        return None
    try:
        user_obj = json.loads(user_raw)
    except Exception:
        return None

    user_id = user_obj.get("id")
    if user_id is None:
        return None

    allowed = allowed_user_ids if allowed_user_ids is not None else _allowed_telegram_user_ids()
    if not allowed or str(user_id) not in allowed:
        return None

    return {
        "id": user_id,
        "username": user_obj.get("username"),
        "first_name": user_obj.get("first_name"),
        "last_name": user_obj.get("last_name"),
    }


def _extract_tma_init_data(request: Request) -> str:
    header_val = request.headers.get(TELEGRAM_INIT_DATA_HEADER, "").strip()
    if header_val:
        return header_val
    auth_header = request.headers.get("Authorization", "").strip()
    if auth_header.lower().startswith("tma "):
        return auth_header[4:].strip()
    return ""


def authenticate_request(request: Request) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
    """Return (is_authenticated, auth_type, user_info)."""
    # 1. Telegram Mini App initData check (works regardless of API_KEYS so UI knows TMA identity)
    tma_raw = _extract_tma_init_data(request)
    if tma_raw:
        tg_user = verify_telegram_init_data(tma_raw)
        if tg_user is not None:
            return True, "tma", tg_user

    # 2. If no API keys configured, open local dev mode
    if not settings.API_KEYS:
        return True, "open", None

    # 3. Single-user X-API-Key check
    key = request.headers.get(settings.API_KEY_HEADER)
    if key and key in settings.API_KEYS:
        return True, "api_key", None

    # 4. Reserved JWT Bearer extension slot for future multi-user support
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer ") and settings.JWT_SECRET:
        # Future multi-user JWT verification hook
        pass

    return False, "none", None


async def require_api_key(request: Request) -> None:
    """Verify X-API-Key or Telegram Mini App initData (with reserved Bearer JWT slot)."""
    ok, auth_type, user_info = authenticate_request(request)
    if ok:
        request.state.auth_type = auth_type
        request.state.auth_user = user_info
        return

    raise api_error(
        status.HTTP_401_UNAUTHORIZED,
        code="UNAUTHORIZED",
        detail="Missing or invalid API key",
    )


@router.get("/me")
async def get_auth_status(request: Request):
    """Lightweight auth probe for Web / TMA frontend startup."""
    ok, auth_type, user_info = authenticate_request(request)
    return {
        "authenticated": ok,
        "auth_type": auth_type,
        "requires_auth": bool(settings.API_KEYS),
        "user": user_info,
    }
