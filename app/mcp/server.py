"""MCP server exposing AI Subscription Assistant tools and resources.

Supports both ``mcp>=2.0`` (``mcp.server.MCPServer``) and ``mcp 1.x``
(``mcp.server.fastmcp.FastMCP``). All logging is directed to ``sys.stderr`` so
stdio JSON-RPC output stays uncorrupted.
"""

from __future__ import annotations

import json
import logging
import sys
from typing import Any, Dict, List, Optional

from app.mcp.service import SubscriptionMcpService

logger = logging.getLogger("app.mcp.server")


def _configure_stderr_logging(level: int = logging.INFO) -> None:
    root = logging.getLogger()
    if not any(isinstance(h, logging.StreamHandler) and h.stream is sys.stderr for h in root.handlers):
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
        root.addHandler(handler)
    root.setLevel(level)


def _import_mcp_server_class():
    try:
        from mcp.server import MCPServer  # type: ignore[import-not-found]

        return MCPServer
    except ImportError:
        try:
            from mcp.server.fastmcp import FastMCP  # type: ignore[import-not-found]

            return FastMCP
        except ImportError as exc:
            raise RuntimeError(
                "未安装 mcp Python SDK。请安装 `pip install 'mcp>=1.0.0'`，"
                "或使用已安装 mcp 的 Python 环境运行 `python -m app.mcp`。"
            ) from exc


def _as_json(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2)


def build_mcp_server(service: Optional[SubscriptionMcpService] = None):
    """Build and wire the MCP server with all subscription assistant tools and resources."""
    server_cls = _import_mcp_server_class()
    svc = service or SubscriptionMcpService()

    mcp = server_cls(
        "ai-subscription-assistant",
        instructions=(
            "AI Subscription Assistant MCP server. Manage subscriptions, inspect/edit "
            "per-subscription configs, discover curated presets, trigger/retry runs, "
            "query push history and semantic RAG memory, and inspect staged pipeline artifacts."
        ),
    )

    # ------------------------------------------------------------------
    # Tools (16)
    # ------------------------------------------------------------------

    @mcp.tool(
        description=(
            "List subscriptions with optional pagination and status/type filters. "
            "Types include: zhihu_hot, rss, folo, lingowhale, api, webpage."
        )
    )
    async def list_subscriptions(
        page: int = 1,
        page_size: int = 20,
        status: Optional[str] = None,
        type: Optional[str] = None,
    ) -> Dict[str, Any]:
        return await svc.list_subscriptions(page=page, page_size=page_size, status=status, type=type)

    @mcp.tool(
        description=(
            "Get full details and live runtime status of a subscription. "
            "`query` accepts full UUID, UUID prefix, exact name, or unique name substring."
        )
    )
    async def get_subscription(query: str) -> Dict[str, Any]:
        return await svc.get_subscription(query=query)

    @mcp.tool(
        description=(
            "Create a new subscription. For quick setup from curated templates, "
            "prefer `match_presets` + `create_subscription_from_preset`."
        )
    )
    async def create_subscription(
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
        return await svc.create_subscription(
            name=name,
            type=type,
            config=config,
            ai_style=ai_style,
            notification_method=notification_method,
            cron_expression=cron_expression,
            webhook_url=webhook_url,
            description=description,
            tags=tags,
        )

    @mcp.tool(
        description=(
            "Recommend curated subscription presets matching Chinese or English interest keywords "
            "(e.g. 'AI 大模型', 'podcast', '知乎', 'hackernews'). Leave `interests` empty to list all presets."
        )
    )
    async def match_presets(interests: str = "", limit: int = 5) -> Dict[str, Any]:
        return await svc.match_presets(interests=interests, limit=limit)

    @mcp.tool(
        description=(
            "Create a subscription in one step from a curated `preset_id` (obtained via `match_presets`), "
            "optionally overriding name, cron_expression, ai_style, notification_method, or config keys."
        )
    )
    async def create_subscription_from_preset(
        preset_id: str,
        name: Optional[str] = None,
        cron_expression: Optional[str] = None,
        ai_style: Optional[str] = None,
        notification_method: Optional[str] = None,
        config_overrides: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        return await svc.create_subscription_from_preset(
            preset_id=preset_id,
            name=name,
            cron_expression=cron_expression,
            ai_style=ai_style,
            notification_method=notification_method,
            config_overrides=config_overrides,
        )

    @mcp.tool(
        description=(
            "Merge updates into a subscription's `config` (preserving untouched keys), "
            "optionally deleting specific config keys or updating ai_style, cron_expression, status, name, or webhook_url. "
            "`query` accepts subscription ID, prefix, or name."
        )
    )
    async def update_subscription_config(
        query: str,
        config_updates: Optional[Dict[str, Any]] = None,
        config_deletes: Optional[List[str]] = None,
        ai_style: Optional[str] = None,
        cron_expression: Optional[str] = None,
        status: Optional[str] = None,
        name: Optional[str] = None,
        webhook_url: Optional[str] = None,
    ) -> Dict[str, Any]:
        return await svc.update_subscription_config(
            query=query,
            config_updates=config_updates,
            config_deletes=config_deletes,
            ai_style=ai_style,
            cron_expression=cron_expression,
            status=status,
            name=name,
            webhook_url=webhook_url,
        )

    @mcp.tool(description="Delete a subscription by ID, prefix, or unique name.")
    async def delete_subscription(query: str) -> Dict[str, Any]:
        return await svc.delete_subscription(query=query)

    @mcp.tool(description="Trigger an immediate fetch + AI summary + push run for a subscription.")
    async def trigger_subscription(query: str) -> Dict[str, Any]:
        return await svc.trigger_subscription(query=query)

    @mcp.tool(description="Reset retry counter and re-queue a failed subscription.")
    async def retry_subscription(query: str) -> Dict[str, Any]:
        return await svc.retry_subscription(query=query)

    @mcp.tool(
        description=(
            "List pushed digest run history (v2.0: /digests/runs, replaces old /history). "
            "Filter by `category` (news/article/podcast/reminder) or `subscription_query` (source name/ID). "
            "`source` is an optional secondary filter."
        )
    )
    async def get_history(
        page: int = 1,
        page_size: int = 10,
        subscription_query: str = "",
        source: str = "",
        category: str = "",
    ) -> Dict[str, Any]:
        return await svc.get_history(
            page=page,
            page_size=page_size,
            subscription_query=subscription_query,
            source=source,
            category=category,
        )

    @mcp.tool(description="Fetch a single digest run's full summary and Telegraph URL by run_id (v2.0: /digests/runs/{id}).")
    async def get_history_detail(history_id: str) -> Dict[str, Any]:
        return await svc.get_history_detail(history_id=history_id)

    @mcp.tool(
        description=(
            "Semantic RAG query over pushed content (v2.0: POST /rag/query, pgvector + pg_trgm). "
            "Returns AI answer, cited sources, and tokens_used. Optional `category` and `days` narrow the window."
        )
    )
    async def rag_query(
        question: str,
        top_k: int = 5,
        score_threshold: float = 0.55,
        category: Optional[str] = None,
        days: Optional[int] = None,
    ) -> Dict[str, Any]:
        return await svc.rag_query(
            question=question,
            top_k=top_k,
            score_threshold=score_threshold,
            category=category,
            days=days,
        )

    @mcp.tool(
        description=(
            "Check AI Subscription Assistant health. `detail_level='basic'` returns health & queues; "
            "`detail_level='detailed'` adds CPU/memory/Redis/AI token usage/RAG index size/subscription counts."
        )
    )
    async def get_system_status(detail_level: str = "basic") -> Dict[str, Any]:
        return await svc.get_system_status(detail_level=detail_level)

    @mcp.tool(
        description=(
            "List recent staged pipeline runs (for debugging/auditing scoring, dedup, enrichment). "
            "Optionally filter by `subscription_query` (ID, prefix, or name)."
        )
    )
    async def list_runs(limit: int = 20, subscription_query: str = "") -> Dict[str, Any]:
        return await svc.list_runs(limit=limit, subscription_query=subscription_query)

    @mcp.tool(
        description=(
            "Inspect a staged pipeline run. Leave `stage` empty to fetch run metadata, "
            "or pass one of: raw, scored, deduped, enriched, rendered."
        )
    )
    async def get_run_stage(run_id: str, stage: str = "") -> Dict[str, Any]:
        return await svc.get_run_stage(run_id=run_id, stage=stage)

    @mcp.tool(
        description=(
            "List v2.0 category digest rules (news/article/podcast/reminder), including scoring, "
            "rubric, enrichment, style, and cron settings."
        )
    )
    async def list_digest_rules(
        category: Optional[str] = None,
        enabled: Optional[bool] = None,
    ) -> Dict[str, Any]:
        return await svc.list_digest_rules(category=category, enabled=enabled)

    @mcp.tool(
        description=(
            "Update a v2.0 digest rule (identified by UUID, category like 'news'/'article'/'podcast', or name). "
            "Controls cron_expression, ai_style, profile, score_threshold, max_items, topic_dedup, "
            "enable_enrichment, enrich_top_n, scoring_rubric, and enabled."
        )
    )
    async def update_digest_rule(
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
        return await svc.update_digest_rule(
            query=query,
            cron_expression=cron_expression,
            ai_style=ai_style,
            profile=profile,
            enable_scoring=enable_scoring,
            score_threshold=score_threshold,
            max_items=max_items,
            default_source_limit=default_source_limit,
            topic_dedup=topic_dedup,
            enable_enrichment=enable_enrichment,
            enrich_top_n=enrich_top_n,
            scoring_rubric=scoring_rubric,
            enabled=enabled,
        )

    @mcp.tool(
        description=(
            "Trigger a v2.0 category digest rule immediately (by UUID, category, or name). "
            "Set fetch_first=True to refresh all enabled sources in that category before scoring and pushing."
        )
    )
    async def trigger_digest_rule(query: str, fetch_first: bool = True) -> Dict[str, Any]:
        return await svc.trigger_digest_rule(query=query, fetch_first=fetch_first)

    @mcp.tool(
        description=(
            "Query items in the v2.0 PostgreSQL content pool with optional category, keyword `q`, "
            "is_read, and is_starred filters."
        )
    )
    async def list_items(
        category: Optional[str] = None,
        q: Optional[str] = None,
        is_read: Optional[bool] = None,
        is_starred: Optional[bool] = None,
        page: int = 1,
        page_size: int = 20,
    ) -> Dict[str, Any]:
        return await svc.list_items(
            category=category,
            q=q,
            is_read=is_read,
            is_starred=is_starred,
            page=page,
            page_size=page_size,
        )

    @mcp.tool(description="Return MCP server tool invocation counters, error counts, and latencies.")
    async def get_mcp_metrics() -> Dict[str, Any]:
        return svc.get_metrics()

    # ------------------------------------------------------------------
    # Resources (5)
    # ------------------------------------------------------------------

    @mcp.resource(
        "sub://digest-rules",
        name="digest-rules-snapshot",
        description="Live snapshot of configured v2.0 category digest rules",
        mime_type="application/json",
    )
    async def resource_digest_rules() -> str:
        return _as_json(await svc.list_digest_rules())

    @mcp.resource(
        "sub://server/info",
        name="server-info",
        description="AI Subscription Assistant MCP server capabilities, tools, and endpoint config",
        mime_type="application/json",
    )
    async def resource_server_info() -> str:
        return _as_json(svc.get_server_info())

    @mcp.resource(
        "sub://metrics",
        name="mcp-metrics",
        description="In-memory MCP tool invocation and error telemetry",
        mime_type="application/json",
    )
    async def resource_metrics() -> str:
        return _as_json(svc.get_metrics())

    @mcp.resource(
        "sub://subscriptions",
        name="subscriptions-snapshot",
        description="Live snapshot of configured subscriptions",
        mime_type="application/json",
    )
    async def resource_subscriptions() -> str:
        return _as_json(await svc.list_subscriptions(page=1, page_size=100))

    @mcp.resource(
        "sub://presets",
        name="subscription-presets",
        description="Curated onboarding subscription presets with multilingual tags",
        mime_type="application/json",
    )
    async def resource_presets() -> str:
        return _as_json(await svc.match_presets(interests="", limit=20))

    return mcp


def run_server(
    *,
    base_url: Optional[str] = None,
    api_key: Optional[str] = None,
    transport: str = "stdio",
) -> None:
    """Start the MCP server over stdio (default), sse, or streamable-http."""
    _configure_stderr_logging()
    svc = SubscriptionMcpService(base_url=base_url, api_key=api_key)
    mcp = build_mcp_server(svc)
    logger.info(
        "Starting AI Subscription Assistant MCP server (transport=%s, base_url=%s)",
        transport,
        svc.base_url,
    )
    mcp.run(transport=transport)  # type: ignore[arg-type]
