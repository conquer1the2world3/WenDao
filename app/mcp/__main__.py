"""CLI entrypoint for `python -m app.mcp`."""

from __future__ import annotations

import argparse
import os
from pathlib import Path


def _load_local_dotenv() -> None:
    """Load repo .env if present without overriding already-set environment variables."""
    try:
        from dotenv import load_dotenv  # type: ignore[import-not-found]
    except ImportError:
        return
    repo_root = Path(__file__).resolve().parents[2]
    env_file = repo_root / ".env"
    if env_file.is_file():
        load_dotenv(env_file, override=False)


def main() -> None:
    _load_local_dotenv()
    parser = argparse.ArgumentParser(
        prog="python -m app.mcp",
        description="Run the AI Subscription Assistant MCP server.",
    )
    parser.add_argument(
        "--base-url",
        default=os.getenv("SUBSCRIPTION_ASSISTANT_BASE_URL", "http://127.0.0.1:8000"),
        help="Base URL of the running AI Subscription Assistant HTTP API (default: http://127.0.0.1:8000)",
    )
    parser.add_argument(
        "--api-key",
        default=None,
        help="API key for X-API-Key header (defaults to SUBSCRIPTION_API_KEY or API_KEY env var)",
    )
    parser.add_argument(
        "--transport",
        choices=("stdio", "sse", "streamable-http"),
        default="stdio",
        help="MCP transport protocol (default: stdio)",
    )
    args = parser.parse_args()

    from app.mcp.server import run_server

    run_server(base_url=args.base_url, api_key=args.api_key, transport=args.transport)


if __name__ == "__main__":
    main()
