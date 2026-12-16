"""In-memory per-tier/model LLM token usage & call accounting (adapted from Horizon's src/ai/tokens.py)."""

from __future__ import annotations

import threading
from dataclasses import asdict, dataclass
from typing import Any, Dict, Optional


@dataclass
class TierModelUsage:
    tier: str
    model: str
    calls: int = 0
    errors: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


_LOCK = threading.Lock()
_USAGE: Dict[str, TierModelUsage] = {}


def _bucket_key(tier: str, model: str) -> str:
    return f"{tier or 'default'}:{model or 'unknown'}"


def record_usage(
    tier: str,
    model: str,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    total_tokens: Optional[int] = None,
) -> None:
    pt = max(0, int(prompt_tokens or 0))
    ct = max(0, int(completion_tokens or 0))
    tt = max(0, int(total_tokens)) if total_tokens is not None else (pt + ct)
    key = _bucket_key(tier, model)
    with _LOCK:
        entry = _USAGE.get(key)
        if entry is None:
            entry = TierModelUsage(tier=tier or "default", model=model or "unknown")
            _USAGE[key] = entry
        entry.calls += 1
        entry.prompt_tokens += pt
        entry.completion_tokens += ct
        entry.total_tokens += tt


def record_error(tier: str, model: str) -> None:
    key = _bucket_key(tier, model)
    with _LOCK:
        entry = _USAGE.get(key)
        if entry is None:
            entry = TierModelUsage(tier=tier or "default", model=model or "unknown")
            _USAGE[key] = entry
        entry.calls += 1
        entry.errors += 1


def get_usage_snapshot() -> Dict[str, Any]:
    with _LOCK:
        buckets = {k: asdict(v) for k, v in _USAGE.items()}
    total_prompt = sum(b["prompt_tokens"] for b in buckets.values())
    total_completion = sum(b["completion_tokens"] for b in buckets.values())
    total_all = sum(b["total_tokens"] for b in buckets.values())
    total_calls = sum(b["calls"] for b in buckets.values())
    total_errors = sum(b["errors"] for b in buckets.values())
    return {
        "total_calls": total_calls,
        "total_errors": total_errors,
        "prompt_tokens": total_prompt,
        "completion_tokens": total_completion,
        "total_tokens": total_all,
        "by_tier_model": buckets,
    }


def reset_usage() -> None:
    with _LOCK:
        _USAGE.clear()
