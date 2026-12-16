"""Native MCP server package for AI Subscription Assistant."""

from app.mcp.errors import (
    ERR_AMBIGUOUS,
    ERR_API_ERROR,
    ERR_CONNECTION,
    ERR_INTERNAL,
    ERR_INVALID_ARGS,
    ERR_NOT_FOUND,
    SubscriptionMcpError,
)
from app.mcp.service import SubscriptionMcpService

__all__ = [
    "SubscriptionMcpService",
    "SubscriptionMcpError",
    "ERR_NOT_FOUND",
    "ERR_AMBIGUOUS",
    "ERR_INVALID_ARGS",
    "ERR_API_ERROR",
    "ERR_CONNECTION",
    "ERR_INTERNAL",
]
