"""Lightweight background async task manager for long-running WenDao operations.

Stores live state in memory and mirrors completed/running snapshots into Redis (TTL 24h)
so mobile/TMA clients can reconnect, recover spinners, and avoid Cloudflare 100s 524 timeouts.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional

from app.core.redis_client import redis_client

logger = logging.getLogger(__name__)

TASK_REDIS_PREFIX = "wendao:task:"
TASK_TTL_SECONDS = 86400  # 24 hours
MAX_MEMORY_TASKS = 200


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class AsyncTaskManager:
    def __init__(self) -> None:
        self._tasks: Dict[str, Dict[str, Any]] = {}
        self._dedup_active: Dict[str, str] = {}
        self._bg_handles: Dict[str, asyncio.Task[Any]] = {}

    async def _persist_redis(self, snapshot: Dict[str, Any]) -> None:
        try:
            r = getattr(redis_client, "redis", None)
            if r is None:
                return
            await r.set(
                f"{TASK_REDIS_PREFIX}{snapshot['task_id']}",
                json.dumps(snapshot, ensure_ascii=False, default=str),
                ex=TASK_TTL_SECONDS,
            )
        except Exception as exc:
            logger.debug(f"Redis persist task skipped: {exc}")

    async def _load_from_redis(self, task_id: str) -> Optional[Dict[str, Any]]:
        try:
            r = getattr(redis_client, "redis", None)
            if r is None:
                return None
            raw = await r.get(f"{TASK_REDIS_PREFIX}{task_id}")
            if not raw:
                return None
            if isinstance(raw, bytes):
                raw = raw.decode("utf-8")
            return json.loads(raw)
        except Exception:
            return None

    def _prune_if_needed(self) -> None:
        if len(self._tasks) <= MAX_MEMORY_TASKS:
            return
        finished = [
            (tid, t.get("created_at", ""))
            for tid, t in self._tasks.items()
            if t.get("status") != "running"
        ]
        finished.sort(key=lambda pair: pair[1])
        excess = len(self._tasks) - MAX_MEMORY_TASKS
        for tid, _ in finished[:excess]:
            self._tasks.pop(tid, None)

    async def submit(
        self,
        *,
        kind: str,
        target_id: Optional[str],
        target_name: str,
        dedup_key: Optional[str],
        runner: Callable[[], Awaitable[Dict[str, Any]]],
    ) -> Dict[str, Any]:
        """Submit a background coroutine; returns existing running task if dedup_key is active."""
        if dedup_key and dedup_key in self._dedup_active:
            existing_id = self._dedup_active[dedup_key]
            existing = self._tasks.get(existing_id)
            if existing and existing.get("status") == "running":
                return dict(existing)
            self._dedup_active.pop(dedup_key, None)

        task_id = str(uuid.uuid4())
        now_iso = _utcnow_iso()
        snapshot: Dict[str, Any] = {
            "task_id": task_id,
            "kind": kind,
            "target_id": target_id,
            "target_name": target_name,
            "status": "running",
            "created_at": now_iso,
            "started_at": now_iso,
            "finished_at": None,
            "result": None,
            "error": None,
        }
        self._tasks[task_id] = snapshot
        if dedup_key:
            self._dedup_active[dedup_key] = task_id
        self._prune_if_needed()
        await self._persist_redis(snapshot)

        async def _execute() -> None:
            try:
                res = await runner()
                snapshot["status"] = "succeeded"
                snapshot["result"] = res
                snapshot["error"] = None
            except asyncio.CancelledError:
                snapshot["status"] = "failed"
                snapshot["error"] = "任务因服务关闭被取消"
                raise
            except Exception as exc:
                logger.exception(f"Async task {kind} ({target_name}, {task_id}) failed: {exc}")
                snapshot["status"] = "failed"
                snapshot["error"] = str(exc) or exc.__class__.__name__
            finally:
                snapshot["finished_at"] = _utcnow_iso()
                if dedup_key and self._dedup_active.get(dedup_key) == task_id:
                    self._dedup_active.pop(dedup_key, None)
                self._bg_handles.pop(task_id, None)
                await self._persist_redis(snapshot)

        handle = asyncio.create_task(_execute(), name=f"wendao-task-{kind}-{task_id[:8]}")
        self._bg_handles[task_id] = handle
        return dict(snapshot)

    async def get_task(self, task_id: str) -> Optional[Dict[str, Any]]:
        snap = self._tasks.get(task_id)
        if snap is not None:
            return dict(snap)
        return await self._load_from_redis(task_id)

    async def list_tasks(
        self,
        *,
        status: Optional[str] = None,
        kind: Optional[str] = None,
        task_ids: Optional[List[str]] = None,
        limit: int = 30,
    ) -> List[Dict[str, Any]]:
        if task_ids is not None:
            out: List[Dict[str, Any]] = []
            for tid in task_ids:
                t = await self.get_task(tid)
                if t is not None:
                    out.append(t)
            return out

        items = [dict(t) for t in self._tasks.values()]
        if status:
            items = [t for t in items if t.get("status") == status]
        if kind:
            items = [t for t in items if t.get("kind") == kind]
        items.sort(key=lambda x: x.get("created_at", ""), reverse=True)
        return items[: max(1, min(limit, 100))]

    async def shutdown(self) -> None:
        handles = list(self._bg_handles.values())
        for h in handles:
            if not h.done():
                h.cancel()
        if handles:
            await asyncio.gather(*handles, return_exceptions=True)
        self._bg_handles.clear()
        self._dedup_active.clear()


task_manager = AsyncTaskManager()
