"""Structured error types for the AI Subscription Assistant MCP layer."""

from typing import Any, Dict, Optional

ERR_NOT_FOUND = "SUB_NOT_FOUND"
ERR_AMBIGUOUS = "SUB_AMBIGUOUS"
ERR_INVALID_ARGS = "SUB_INVALID_ARGS"
ERR_API_ERROR = "SUB_API_ERROR"
ERR_CONNECTION = "SUB_CONNECTION_ERROR"
ERR_INTERNAL = "SUB_INTERNAL_ERROR"


class SubscriptionMcpError(Exception):
    """Typed MCP error translated into a structured JSON error envelope."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status_code: Optional[int] = None,
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = details or {}

    def to_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "code": self.code,
            "message": self.message,
        }
        if self.status_code is not None:
            payload["status_code"] = self.status_code
        if self.details:
            payload["details"] = self.details
        return payload
