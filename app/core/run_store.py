"""Staged pipeline run artifact persistence with cascading downstream invalidation.

Adapted from Horizon's src/mcp/run_store.py, stored in Redis with 7-day TTL so
intermediate stages (raw -> scored -> filtered -> enriched -> rendered) can be
inspected for debugging and replay without unbounded memory growth.
"""

from __future__ import annotations

import json
import logging
import re
import time
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

from app.core.redis_client import redis_client

logger = logging.getLogger(__name__)

STAGES = ("raw", "scored", "filtered", "enriched", "rendered")
RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{2,64}$")
RUN_TTL_SECONDS = 7 * 24 * 3600
MAX_RECENT_RUNS = 100
RECENT_RUNS_KEY = "runs:recent"


def _strip_heavy_fields(payload: Any) -> Any:
    """Remove bulky HTML/raw audio fields from stored snapshots to protect Redis RAM."""
    if isinstance(payload, list):
        return [_strip_heavy_fields(x) for x in payload]
    if isinstance(payload, dict):
        out = {}
        for k, v in payload.items():
            if k == "content_html":
                continue
            if k in ("content", "transcription", "full_translation") and isinstance(v, str) and len(v) > 2000:
                out[k] = v[:2000] + "...(truncated)"
            else:
                out[k] = _strip_heavy_fields(v)
        return out
    return payload


class RunStore:
    """Redis-backed staged artifact store with cascading invalidation."""

    @staticmethod
    def new_run_id(subscription_id: str = "") -> str:
        ts = datetime.now().strftime("%Y%m%d%H%M%S")
        short = uuid.uuid4().hex[:8]
        prefix = re.sub(r"[^A-Za-z0-9]", "", subscription_id)[:8]
        return f"run_{ts}_{prefix}_{short}" if prefix else f"run_{ts}_{short}"

    @staticmethod
    def _validate_run_id(run_id: str) -> str:
        if not run_id or not RUN_ID_RE.match(run_id):
            raise ValueError(f"Invalid run_id: {run_id!r}")
        return run_id

    @staticmethod
    def _validate_stage(stage: str) -> str:
        if stage not in STAGES:
            raise ValueError(f"Unknown stage {stage!r}; expected one of {STAGES}")
        return stage

    @staticmethod
    def _stage_key(run_id: str, stage: str) -> str:
        return f"run:{run_id}:stage:{stage}"

    @staticmethod
    def _meta_key(run_id: str) -> str:
        return f"run:{run_id}:meta"

    async def invalidate_after(self, run_id: str, stage: str) -> List[str]:
        """Delete all downstream stage artifacts and metadata prefixes after `stage`."""
        self._validate_run_id(run_id)
        self._validate_stage(stage)
        idx = STAGES.index(stage)
        downstream = list(STAGES[idx + 1 :])
        if not downstream or not redis_client.redis:
            return []

        keys = [self._stage_key(run_id, s) for s in downstream]
        try:
            await redis_client.redis.delete(*keys)
            meta = await self.get_meta(run_id)
            if meta:
                stages_list = [s for s in (meta.get("stages") or []) if s not in downstream]
                meta["stages"] = stages_list
                stage_meta = meta.get("stage_meta") or {}
                for ds in downstream:
                    stage_meta.pop(ds, None)
                meta["stage_meta"] = stage_meta
                meta["updated_at"] = datetime.now().isoformat()
                await redis_client.redis.set(
                    self._meta_key(run_id),
                    json.dumps(meta, ensure_ascii=False),
                    ex=RUN_TTL_SECONDS,
                )
        except Exception as exc:
            logger.warning(f"级联失效下游阶段失败 ({run_id}/{stage}): {exc}")
        return downstream

    async def save_stage(
        self,
        run_id: str,
        subscription_id: str,
        stage: str,
        payload: Any,
        *,
        stage_meta: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """Persist a stage snapshot and cascade-invalidate any stale downstream stages."""
        self._validate_run_id(run_id)
        self._validate_stage(stage)
        if not redis_client.redis:
            return False

        try:
            await self.invalidate_after(run_id, stage)
            sanitized = _strip_heavy_fields(payload)
            await redis_client.redis.set(
                self._stage_key(run_id, stage),
                json.dumps(sanitized, ensure_ascii=False),
                ex=RUN_TTL_SECONDS,
            )

            now_iso = datetime.now().isoformat()
            meta = await self.get_meta(run_id) or {
                "run_id": run_id,
                "subscription_id": subscription_id,
                "created_at": now_iso,
                "stages": [],
                "stage_meta": {},
            }
            if stage not in meta["stages"]:
                meta["stages"].append(stage)
            meta["stages"] = [s for s in STAGES if s in meta["stages"]]
            if stage_meta:
                meta.setdefault("stage_meta", {})[stage] = stage_meta
            meta["updated_at"] = now_iso

            await redis_client.redis.set(
                self._meta_key(run_id),
                json.dumps(meta, ensure_ascii=False),
                ex=RUN_TTL_SECONDS,
            )
            await redis_client.redis.zadd(RECENT_RUNS_KEY, {run_id: time.time()})
            # Keep ZSET bounded
            total = await redis_client.redis.zcard(RECENT_RUNS_KEY)
            if total and total > MAX_RECENT_RUNS:
                await redis_client.redis.zremrangebyrank(RECENT_RUNS_KEY, 0, total - MAX_RECENT_RUNS - 1)
            return True
        except Exception as exc:
            logger.warning(f"保存运行阶段快照失败 ({run_id}/{stage}): {exc}")
            return False

    async def get_meta(self, run_id: str) -> Optional[Dict[str, Any]]:
        self._validate_run_id(run_id)
        if not redis_client.redis:
            return None
        try:
            raw = await redis_client.redis.get(self._meta_key(run_id))
            if not raw:
                return None
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else None
        except Exception as exc:
            logger.warning(f"读取运行元数据损坏/失败 ({run_id}): {exc}")
            return None

    async def get_stage(self, run_id: str, stage: str) -> Optional[Any]:
        self._validate_run_id(run_id)
        self._validate_stage(stage)
        if not redis_client.redis:
            return None
        try:
            raw = await redis_client.redis.get(self._stage_key(run_id, stage))
            if not raw:
                return None
            return json.loads(raw)
        except Exception as exc:
            logger.warning(f"读取运行阶段失败 ({run_id}/{stage}): {exc}")
            return None

    async def list_runs(
        self,
        *,
        limit: int = 20,
        subscription_id: str = "",
    ) -> List[Dict[str, Any]]:
        """List recent healthy runs, skipping any corrupt/expired metadata safely."""
        if not redis_client.redis:
            return []
        try:
            fetch_n = max(limit * 3, 50) if subscription_id else limit
            run_ids = await redis_client.redis.zrevrange(RECENT_RUNS_KEY, 0, fetch_n - 1)
        except Exception as exc:
            logger.warning(f"列出运行记录失败: {exc}")
            return []

        runs: List[Dict[str, Any]] = []
        for rid in run_ids:
            try:
                meta = await self.get_meta(rid)
            except ValueError:
                continue
            if not meta:
                continue
            if subscription_id and meta.get("subscription_id") != subscription_id:
                continue
            runs.append(meta)
            if len(runs) >= limit:
                break
        return runs


run_store = RunStore()
