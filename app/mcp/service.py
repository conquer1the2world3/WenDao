"""Pure-Python MCP service layer backed by the FastAPI HTTP API.

Decoupled from the ``mcp`` SDK so all tools, fuzzy resolution, error envelopes,
and metrics can be unit-tested in any environment without requiring the SDK.
"""

from __future__ import annotations

import json
import logging
import os
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional
from urllib.parse import urlparse

import httpx

from app.mcp.errors import (
    ERR_AMBIGUOUS,
    ERR_API_ERROR,
    ERR_CONNECTION,
    ERR_INTERNAL,
    ERR_INVALID_ARGS,
    ERR_NOT_FOUND,
    SubscriptionMcpError,
)

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "http://127.0.0.1:8000"
VALID_RUN_STAGES = ("raw", "scored", "deduped", "enriched", "rendered")


def _is_local_url(url: str) -> bool:
    try:
        host = (urlparse(url).hostname or "").lower()
    except Exception:
        return False
    return host in ("127.0.0.1", "localhost", "::1")


def _read_env_fallback(key: str) -> str:
    val = os.getenv(key, "").strip()
    if val:
        return val
    # Fallback to project .env when launched without exported env vars
    try:
        from pathlib import Path
        env_path = Path(__file__).resolve().parents[2] / ".env"
        if env_path.is_file():
            for line in env_path.read_text(encoding="utf-8").splitlines():
                s = line.strip()
                if s and not s.startswith("#") and "=" in s:
                    k, v = s.split("=", 1)
                    if k.strip() == key:
                        return v.strip()
    except Exception:
        pass
    return ""


def _resolve_default_api_key() -> str:
    direct = _read_env_fallback("SUBSCRIPTION_API_KEY") or _read_env_fallback("API_KEY")
    if direct:
        return direct
    raw_keys = _read_env_fallback("API_KEYS")
    if not raw_keys:
        return ""
    if raw_keys.startswith("["):
        try:
            parsed = json.loads(raw_keys)
            if isinstance(parsed, list):
                for item in parsed:
                    s = str(item).strip()
                    if s:
                        return s
        except Exception:
            pass
    for part in raw_keys.split(","):
        cleaned = part.strip().strip('"').strip("'")
        if cleaned:
            return cleaned
    return ""


class _McpMetrics:
    def __init__(self) -> None:
        self._started_at = time.monotonic()
        self.tool_calls_total: int = 0
        self.tool_calls_by_name: Dict[str, int] = {}
        self.tool_errors_by_code: Dict[str, int] = {}
        self.tool_last_duration_ms: Dict[str, float] = {}

    def record(self, tool: str, duration_ms: float, error_code: Optional[str] = None) -> None:
        self.tool_calls_total += 1
        self.tool_calls_by_name[tool] = self.tool_calls_by_name.get(tool, 0) + 1
        self.tool_last_duration_ms[tool] = round(duration_ms, 2)
        if error_code:
            self.tool_errors_by_code[error_code] = self.tool_errors_by_code.get(error_code, 0) + 1

    def snapshot(self) -> Dict[str, Any]:
        return {
            "uptime_seconds": round(time.monotonic() - self._started_at, 2),
            "tool_calls_total": self.tool_calls_total,
            "tool_calls_by_name": dict(self.tool_calls_by_name),
            "tool_errors_by_code": dict(self.tool_errors_by_code),
            "tool_last_duration_ms": dict(self.tool_last_duration_ms),
        }


class SubscriptionMcpService:
    """Async HTTP facade powering the AI Subscription Assistant MCP server."""

    def __init__(
        self,
        base_url: Optional[str] = None,
        api_key: Optional[str] = None,
        timeout: float = 30.0,
        client_factory: Optional[Callable[[], httpx.AsyncClient]] = None,
    ) -> None:
        resolved_base = (
            base_url
            or _read_env_fallback("SUBSCRIPTION_ASSISTANT_BASE_URL")
            or DEFAULT_BASE_URL
        ).rstrip("/")
        resolved_key = (
            api_key
            if api_key is not None
            else _resolve_default_api_key()
        )
        self.base_url = resolved_base
        self.api_key = resolved_key
        self.api_key_header = _read_env_fallback("API_KEY_HEADER") or "X-API-Key"
        self.timeout = timeout
        self._client_factory = client_factory
        self._metrics = _McpMetrics()

    def _headers(self) -> Dict[str, str]:
        headers = {"Accept": "application/json"}
        if self.api_key:
            headers[self.api_key_header] = self.api_key
        return headers

    def _create_client(self) -> httpx.AsyncClient:
        if self._client_factory is not None:
            return self._client_factory()
        return httpx.AsyncClient(
            base_url=self.base_url,
            timeout=self.timeout,
            trust_env=not _is_local_url(self.base_url),
        )

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        json_body: Optional[Dict[str, Any]] = None,
    ) -> Any:
        clean_params = {k: v for k, v in (params or {}).items() if v is not None and v != ""}
        try:
            async with self._create_client() as client:
                resp = await client.request(
                    method,
                    path,
                    params=clean_params or None,
                    json=json_body,
                    headers=self._headers(),
                )
        except httpx.HTTPError as exc:
            raise SubscriptionMcpError(
                ERR_CONNECTION,
                f"无法连接到订阅助手服务 ({self.base_url}): {exc}",
            ) from exc

        if resp.status_code == 204:
            return {"deleted": True}

        if resp.status_code >= 400:
            detail: Any = resp.text[:400]
            try:
                body = resp.json()
                detail = body.get("detail", body)
            except Exception:
                pass
            code = ERR_NOT_FOUND if resp.status_code == 404 else ERR_API_ERROR
            raise SubscriptionMcpError(
                code,
                f"API 请求失败 ({resp.status_code}): {detail}",
                status_code=resp.status_code,
                details={"path": path, "detail": detail},
            )

        if not resp.content:
            return {}
        return resp.json()

    async def _execute(self, tool_name: str, fn: Callable[[], Awaitable[Any]]) -> Dict[str, Any]:
        started = time.perf_counter()
        try:
            data = await fn()
            duration_ms = (time.perf_counter() - started) * 1000.0
            self._metrics.record(tool_name, duration_ms)
            return {
                "ok": True,
                "tool": tool_name,
                "data": data,
                "meta": {
                    "duration_ms": round(duration_ms, 2),
                },
            }
        except SubscriptionMcpError as exc:
            duration_ms = (time.perf_counter() - started) * 1000.0
            self._metrics.record(tool_name, duration_ms, error_code=exc.code)
            return {
                "ok": False,
                "tool": tool_name,
                "error": exc.to_dict(),
                "meta": {
                    "duration_ms": round(duration_ms, 2),
                },
            }
        except Exception as exc:
            duration_ms = (time.perf_counter() - started) * 1000.0
            self._metrics.record(tool_name, duration_ms, error_code=ERR_INTERNAL)
            logger.exception("Unexpected MCP error in %s", tool_name)
            return {
                "ok": False,
                "tool": tool_name,
                "error": {
                    "code": ERR_INTERNAL,
                    "message": f"内部错误: {exc}",
                },
                "meta": {
                    "duration_ms": round(duration_ms, 2),
                },
            }

    async def _resolve_subscription(self, query: str) -> Dict[str, Any]:
        """Resolve a source by exact ID, ID prefix, exact name, or substring name (v2.0: /sources)."""
        q = (query or "").strip()
        if not q:
            raise SubscriptionMcpError(ERR_INVALID_ARGS, "订阅标识 (query) 不能为空")

        listing = await self._request("GET", "/api/v1/sources/", params={"page": 1, "page_size": 100})
        items: List[Dict[str, Any]] = listing.get("items") or []
        q_lower = q.lower()

        # 1. Exact ID
        for item in items:
            if str(item.get("id", "")) == q:
                return item

        # 2. ID prefix
        id_prefix = [item for item in items if str(item.get("id", "")).lower().startswith(q_lower)]
        if len(id_prefix) == 1:
            return id_prefix[0]
        if len(id_prefix) > 1:
            raise SubscriptionMcpError(
                ERR_AMBIGUOUS,
                f"订阅 ID 前缀 '{q}' 匹配到多个订阅，请提供更精确的 ID 或名称",
                details={"candidates": [{"id": x.get("id"), "name": x.get("name")} for x in id_prefix[:8]]},
            )

        # 3. Exact name (case-insensitive)
        exact_name = [item for item in items if str(item.get("name", "")).strip().lower() == q_lower]
        if len(exact_name) == 1:
            return exact_name[0]
        if len(exact_name) > 1:
            raise SubscriptionMcpError(
                ERR_AMBIGUOUS,
                f"存在多个同名订阅 '{q}'，请使用订阅 ID 指定",
                details={"candidates": [{"id": x.get("id"), "name": x.get("name")} for x in exact_name[:8]]},
            )

        # 4. Substring name
        partial_name = [item for item in items if q_lower in str(item.get("name", "")).lower()]
        if len(partial_name) == 1:
            return partial_name[0]
        if len(partial_name) > 1:
            raise SubscriptionMcpError(
                ERR_AMBIGUOUS,
                f"关键词 '{q}' 匹配到 {len(partial_name)} 个订阅，请提供更精确的名称或 ID",
                details={"candidates": [{"id": x.get("id"), "name": x.get("name")} for x in partial_name[:8]]},
            )

        raise SubscriptionMcpError(ERR_NOT_FOUND, f"未找到匹配的订阅: {q}")

    # ------------------------------------------------------------------
    # Subscriptions CRUD & Actions
    # ------------------------------------------------------------------

    async def list_subscriptions(
        self,
        page: int = 1,
        page_size: int = 20,
        status: Optional[str] = None,
        type: Optional[str] = None,
    ) -> Dict[str, Any]:
        async def _op() -> Dict[str, Any]:
            # v2.0: /sources supports category/provider/enabled filters; map legacy `type` to provider, `status` to enabled
            params: Dict[str, Any] = {
                "page": max(1, int(page)),
                "page_size": max(1, min(100, int(page_size))),
            }
            if type:
                params["provider"] = type
            if status:
                params["enabled"] = "true" if status in ("enabled", "active", "running") else "false"
            return await self._request("GET", "/api/v1/sources/", params=params)

        return await self._execute("list_subscriptions", _op)

    async def get_subscription(self, query: str) -> Dict[str, Any]:
        async def _op() -> Dict[str, Any]:
            matched = await self._resolve_subscription(query)
            sub_id = matched["id"]
            detail = await self._request("GET", f"/api/v1/sources/{sub_id}")
            # v2.0 has no /status subroute; use last_status / last_fetched_at from source detail
            detail["runtime_status"] = detail.get("last_status")
            return detail

        return await self._execute("get_subscription", _op)

    async def create_subscription(
        self,
        name: str,
        type: str,
        config: Optional[Dict[str, Any]] = None,
        ai_style: str = "normal",
        notification_method: str = "telegram",
        cron_expression: Optional[str] = None,
        webhook_url: Optional[str] = None,
        description: Optional[str] = None,
        tags: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        async def _op() -> Dict[str, Any]:
            if not (name or "").strip():
                raise SubscriptionMcpError(ERR_INVALID_ARGS, "订阅名称不能为空")
            if not (type or "").strip():
                raise SubscriptionMcpError(ERR_INVALID_ARGS, "订阅类型不能为空")
            # v2.0: provider + category + fetch_config; ai_style/notification/cron/webhook belong to a DigestRule, not a Source.
            # Create the Source here; push rules are managed via /digests/rules separately.
            payload: Dict[str, Any] = {
                "name": name.strip(),
                "provider": type.strip(),
                "fetch_config": config or {},
                "enabled": True,
            }
            if cron_expression:
                payload["fetch_cron"] = cron_expression.strip()
            return await self._request("POST", "/api/v1/sources/", json_body=payload)

        return await self._execute("create_subscription", _op)

    async def match_presets(self, interests: str = "", limit: int = 5) -> Dict[str, Any]:
        async def _op() -> Dict[str, Any]:
            return await self._request(
                "GET",
                "/api/v1/sources/presets",
                params={"q": (interests or "").strip(), "limit": max(1, min(20, int(limit)))},
            )

        return await self._execute("match_presets", _op)

    async def create_subscription_from_preset(
        self,
        preset_id: str,
        name: Optional[str] = None,
        cron_expression: Optional[str] = None,
        ai_style: Optional[str] = None,
        notification_method: Optional[str] = None,
        config_overrides: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        async def _op() -> Dict[str, Any]:
            if not (preset_id or "").strip():
                raise SubscriptionMcpError(ERR_INVALID_ARGS, "preset_id 不能为空")
            payload: Dict[str, Any] = {"preset_id": preset_id.strip()}
            if name:
                payload["name"] = name.strip()
            if cron_expression:
                payload["fetch_cron"] = cron_expression.strip()
            if config_overrides:
                payload["fetch_config_overrides"] = config_overrides
            return await self._request("POST", "/api/v1/sources/from-preset", json_body=payload)

        return await self._execute("create_subscription_from_preset", _op)

    async def update_subscription_config(
        self,
        query: str,
        config_updates: Optional[Dict[str, Any]] = None,
        config_deletes: Optional[List[str]] = None,
        ai_style: Optional[str] = None,
        cron_expression: Optional[str] = None,
        status: Optional[str] = None,
        name: Optional[str] = None,
        webhook_url: Optional[str] = None,
    ) -> Dict[str, Any]:
        async def _op() -> Dict[str, Any]:
            matched = await self._resolve_subscription(query)
            sub_id = matched["id"]
            current = await self._request("GET", f"/api/v1/sources/{sub_id}")
            # v2.0: source field is fetch_config; ai_style/cron/status/name/webhook belong to DigestRule, not Source
            merged_config = dict(current.get("fetch_config") or {})

            updated_keys: List[str] = []
            deleted_keys: List[str] = []

            if config_updates:
                for k, v in config_updates.items():
                    merged_config[k] = v
                    updated_keys.append(k)
            if config_deletes:
                for k in config_deletes:
                    if k in merged_config:
                        del merged_config[k]
                        deleted_keys.append(k)

            body: Dict[str, Any] = {}
            if config_updates or config_deletes:
                body["fetch_config"] = merged_config
            if cron_expression is not None:
                body["fetch_cron"] = cron_expression or None
            if name is not None:
                body["name"] = name
            if status is not None:
                body["enabled"] = status in ("enabled", "active", "running")

            if not body:
                raise SubscriptionMcpError(
                    ERR_INVALID_ARGS,
                    "未提供任何要更新的字段（v2.0：ai_style/cron/webhook 属于 DigestRule，请改用 /digests/rules 接口）",
                )

            updated = await self._request("PUT", f"/api/v1/sources/{sub_id}", json_body=body)
            return {
                "subscription": updated,
                "changed": {
                    "config_updated_keys": updated_keys,
                    "config_deleted_keys": deleted_keys,
                    "fields": [k for k in body.keys() if k != "fetch_config"],
                },
            }

        return await self._execute("update_subscription_config", _op)

    async def delete_subscription(self, query: str) -> Dict[str, Any]:
        async def _op() -> Dict[str, Any]:
            matched = await self._resolve_subscription(query)
            sub_id = matched["id"]
            await self._request("DELETE", f"/api/v1/sources/{sub_id}", params={"delete_items": "false"})
            return {
                "deleted": True,
                "subscription_id": sub_id,
                "name": matched.get("name"),
            }

        return await self._execute("delete_subscription", _op)

    async def trigger_subscription(self, query: str) -> Dict[str, Any]:
        async def _op() -> Dict[str, Any]:
            matched = await self._resolve_subscription(query)
            sub_id = matched["id"]
            # v2.0: /sources/{id}/fetch replaces the old /trigger
            res = await self._request("POST", f"/api/v1/sources/{sub_id}/fetch")
            res["name"] = matched.get("name")
            return res

        return await self._execute("trigger_subscription", _op)

    async def retry_subscription(self, query: str) -> Dict[str, Any]:
        async def _op() -> Dict[str, Any]:
            matched = await self._resolve_subscription(query)
            sub_id = matched["id"]
            # v2.0 has no /retry; re-fetch is the equivalent recovery path
            res = await self._request("POST", f"/api/v1/sources/{sub_id}/fetch")
            res["name"] = matched.get("name")
            res["note"] = "v2.0 无 retry 端点，已用 fetch 代替（重抓一次即为重试）"
            return res

        return await self._execute("retry_subscription", _op)

    # ------------------------------------------------------------------
    # v2.0 Digest Rules & Items
    # ------------------------------------------------------------------

    async def _resolve_digest_rule(self, query: str) -> Dict[str, Any]:
        q = (query or "").strip()
        if not q:
            raise SubscriptionMcpError(ERR_INVALID_ARGS, "推送规则标识 (query) 不能为空")
        listing = await self._request("GET", "/api/v1/digests/rules")
        rules: List[Dict[str, Any]] = listing.get("items") or []
        ql = q.lower()
        for r in rules:
            if str(r.get("id", "")) == q:
                return r
        by_cat = [r for r in rules if str(r.get("category", "")).lower() == ql]
        if len(by_cat) == 1:
            return by_cat[0]
        by_name = [r for r in rules if ql in str(r.get("name", "")).lower()]
        if len(by_name) == 1:
            return by_name[0]
        if len(by_name) > 1 or len(by_cat) > 1:
            cands = by_name if len(by_name) > 1 else by_cat
            raise SubscriptionMcpError(
                ERR_AMBIGUOUS,
                f"规则标识 '{q}' 匹配到多个推送规则，请提供完整 ID 或名称",
                details={"candidates": [{"id": x.get("id"), "name": x.get("name"), "category": x.get("category")} for x in cands]},
            )
        raise SubscriptionMcpError(ERR_NOT_FOUND, f"未找到匹配的推送规则: {q}")

    async def list_digest_rules(
        self,
        category: Optional[str] = None,
        enabled: Optional[bool] = None,
    ) -> Dict[str, Any]:
        async def _op() -> Dict[str, Any]:
            params: Dict[str, Any] = {}
            if category:
                params["category"] = category
            if enabled is not None:
                params["enabled"] = "true" if enabled else "false"
            return await self._request("GET", "/api/v1/digests/rules", params=params)

        return await self._execute("list_digest_rules", _op)

    async def update_digest_rule(
        self,
        query: str,
        cron_expression: Optional[str] = None,
        ai_style: Optional[str] = None,
        profile: Optional[str] = None,
        enable_scoring: Optional[bool] = None,
        score_threshold: Optional[float] = None,
        max_items: Optional[int] = None,
        default_source_limit: Optional[int] = None,
        topic_dedup: Optional[bool] = None,
        enable_enrichment: Optional[bool] = None,
        enrich_top_n: Optional[int] = None,
        scoring_rubric: Optional[str] = None,
        enabled: Optional[bool] = None,
    ) -> Dict[str, Any]:
        async def _op() -> Dict[str, Any]:
            rule = await self._resolve_digest_rule(query)
            body: Dict[str, Any] = {}
            for k, v in (
                ("cron_expression", cron_expression),
                ("ai_style", ai_style),
                ("profile", profile),
                ("enable_scoring", enable_scoring),
                ("score_threshold", score_threshold),
                ("max_items", max_items),
                ("default_source_limit", default_source_limit),
                ("topic_dedup", topic_dedup),
                ("enable_enrichment", enable_enrichment),
                ("enrich_top_n", enrich_top_n),
                ("scoring_rubric", scoring_rubric),
                ("enabled", enabled),
            ):
                if v is not None:
                    body[k] = v
            if not body:
                raise SubscriptionMcpError(ERR_INVALID_ARGS, "未提供任何要更新的推送规则字段")
            return await self._request("PUT", f"/api/v1/digests/rules/{rule['id']}", json_body=body)

        return await self._execute("update_digest_rule", _op)

    async def trigger_digest_rule(self, query: str, fetch_first: bool = True) -> Dict[str, Any]:
        async def _op() -> Dict[str, Any]:
            rule = await self._resolve_digest_rule(query)
            res = await self._request(
                "POST",
                f"/api/v1/digests/rules/{rule['id']}/trigger",
                json_body={"fetch_first": bool(fetch_first)},
            )
            res["rule_name"] = rule.get("name")
            return res

        return await self._execute("trigger_digest_rule", _op)

    async def list_items(
        self,
        category: Optional[str] = None,
        q: Optional[str] = None,
        is_read: Optional[bool] = None,
        is_starred: Optional[bool] = None,
        page: int = 1,
        page_size: int = 20,
    ) -> Dict[str, Any]:
        async def _op() -> Dict[str, Any]:
            params: Dict[str, Any] = {
                "page": max(1, int(page)),
                "page_size": max(1, min(100, int(page_size))),
            }
            if category:
                params["category"] = category
            if q and q.strip():
                params["q"] = q.strip()
            if is_read is not None:
                params["is_read"] = "true" if is_read else "false"
            if is_starred is not None:
                params["is_starred"] = "true" if is_starred else "false"
            return await self._request("GET", "/api/v1/items/", params=params)

        return await self._execute("list_items", _op)

    # ------------------------------------------------------------------
    # History & RAG
    # ------------------------------------------------------------------

    async def get_history(
        self,
        page: int = 1,
        page_size: int = 10,
        subscription_query: str = "",
        source: str = "",
        category: str = "",
    ) -> Dict[str, Any]:
        async def _op() -> Dict[str, Any]:
            # v2.0: /digests/runs replaces /history; `category` is the natural filter (news/article/podcast/reminder)
            params: Dict[str, Any] = {
                "page": max(1, int(page)),
                "page_size": max(1, min(100, int(page_size))),
            }
            if (category or "").strip():
                params["category"] = category.strip()
            elif (subscription_query or "").strip():
                matched = await self._resolve_subscription(subscription_query)
                # source detail carries the category; map source → category filter
                params["category"] = matched.get("category") or "news"
            if (source or "").strip():
                params["source"] = source.strip()
            return await self._request("GET", "/api/v1/digests/runs", params=params)

        return await self._execute("get_history", _op)

    async def get_history_detail(self, history_id: str) -> Dict[str, Any]:
        async def _op() -> Dict[str, Any]:
            hid = (history_id or "").strip()
            if not hid:
                raise SubscriptionMcpError(ERR_INVALID_ARGS, "history_id 不能为空")
            # v2.0: /digests/runs/{run_id} replaces /history/{id}
            return await self._request("GET", f"/api/v1/digests/runs/{hid}")

        return await self._execute("get_history_detail", _op)

    async def rag_query(
        self,
        question: str,
        top_k: int = 5,
        score_threshold: float = 0.55,
        category: Optional[str] = None,
        days: Optional[int] = None,
    ) -> Dict[str, Any]:
        async def _op() -> Dict[str, Any]:
            q = (question or "").strip()
            if not q:
                raise SubscriptionMcpError(ERR_INVALID_ARGS, "question 不能为空")
            body: Dict[str, Any] = {
                "query": q,
                "top_k": max(1, min(20, int(top_k))),
            }
            if category:
                body["category"] = category
            if days:
                body["days"] = int(days)
            # v2.0 rag body uses `query`/`category`/`days`/`top_k` (no score_threshold); keep response shape
            return await self._request("POST", "/api/v1/rag/query", json_body=body)

        return await self._execute("rag_query", _op)

    # ------------------------------------------------------------------
    # Health, Staged Runs & Telemetry
    # ------------------------------------------------------------------

    async def get_system_status(self, detail_level: str = "basic") -> Dict[str, Any]:
        async def _op() -> Dict[str, Any]:
            level = (detail_level or "basic").strip().lower()
            if level not in ("basic", "detailed"):
                raise SubscriptionMcpError(
                    ERR_INVALID_ARGS,
                    "detail_level 仅支持 'basic' 或 'detailed'",
                )
            if level == "basic":
                health = await self._request("GET", "/api/v1/health/")
                return {"level": "basic", "health": health}

            detailed = await self._request("GET", "/api/v1/health/detailed")
            # v2.0: sources summary + items stats + rag stats
            subs = await self._request("GET", "/api/v1/sources/", params={"page": 1, "page_size": 100})
            items = subs.get("items") or []
            enabled_counts: Dict[str, int] = {}
            for item in items:
                st = "enabled" if item.get("enabled") else "disabled"
                enabled_counts[st] = enabled_counts.get(st, 0) + 1

            items_stats: Optional[Dict[str, Any]] = None
            try:
                items_stats = await self._request("GET", "/api/v1/items/stats")
            except SubscriptionMcpError:
                pass

            rag_status: Optional[Dict[str, Any]] = None
            try:
                rag_status = await self._request("GET", "/api/v1/rag/stats")
            except SubscriptionMcpError:
                pass

            return {
                "level": "detailed",
                "health": detailed,
                "rag": rag_status,
                "items_stats": items_stats,
                "sources_summary": {
                    "total": subs.get("total", len(items)),
                    "by_enabled": enabled_counts,
                },
            }

        return await self._execute("get_system_status", _op)

    async def list_runs(self, limit: int = 20, subscription_query: str = "") -> Dict[str, Any]:
        async def _op() -> Dict[str, Any]:
            sub_id = ""
            if (subscription_query or "").strip():
                matched = await self._resolve_subscription(subscription_query)
                sub_id = matched["id"]
            return await self._request(
                "GET",
                "/api/v1/runs/",
                params={"limit": max(1, min(100, int(limit))), "subscription_id": sub_id},
            )

        return await self._execute("list_runs", _op)

    async def get_run_stage(self, run_id: str, stage: str = "") -> Dict[str, Any]:
        async def _op() -> Dict[str, Any]:
            rid = (run_id or "").strip()
            if not rid:
                raise SubscriptionMcpError(ERR_INVALID_ARGS, "run_id 不能为空")
            st = (stage or "").strip().lower()
            if not st:
                return await self._request("GET", f"/api/v1/runs/{rid}")
            if st not in VALID_RUN_STAGES:
                raise SubscriptionMcpError(
                    ERR_INVALID_ARGS,
                    f"无效 stage '{st}'，可选: {', '.join(VALID_RUN_STAGES)}",
                )
            return await self._request("GET", f"/api/v1/runs/{rid}/stage/{st}")

        return await self._execute("get_run_stage", _op)

    def get_metrics(self) -> Dict[str, Any]:
        return {
            "ok": True,
            "tool": "get_mcp_metrics",
            "data": self._metrics.snapshot(),
        }

    def get_server_info(self) -> Dict[str, Any]:
        return {
            "name": "ai-subscription-assistant",
            "version": "2.0.0",
            "base_url": self.base_url,
            "api_key_configured": bool(self.api_key),
            "tools": [
                "list_subscriptions",
                "get_subscription",
                "create_subscription",
                "match_presets",
                "create_subscription_from_preset",
                "update_subscription_config",
                "delete_subscription",
                "trigger_subscription",
                "retry_subscription",
                "get_history",
                "get_history_detail",
                "rag_query",
                "get_system_status",
                "list_runs",
                "get_run_stage",
                "get_mcp_metrics",
            ],
            "resources": [
                "sub://server/info",
                "sub://metrics",
                "sub://subscriptions",
                "sub://presets",
            ],
        }
