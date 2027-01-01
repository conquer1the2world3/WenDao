"""Tests for AsyncTaskManager and /api/v1/tasks + async heavy endpoints."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from httpx import AsyncClient

from app.core.config import settings
from app.core.task_manager import AsyncTaskManager
from app.main import app


@pytest.mark.asyncio
async def test_task_manager_dedup_success_and_failure():
    mgr = AsyncTaskManager()
    gate = asyncio.Event()

    async def slow_ok():
        await gate.wait()
        return {"item_ids": ["a", "b"], "passed_item_ids": ["c"]}

    t1 = await mgr.submit(
        kind="digest_trigger",
        target_id="rule-1",
        target_name="每日新闻早报",
        dedup_key="digest_rule:rule-1",
        runner=slow_ok,
    )
    # Submitting same dedup_key while running returns the same task_id
    t2 = await mgr.submit(
        kind="digest_trigger",
        target_id="rule-1",
        target_name="每日新闻早报",
        dedup_key="digest_rule:rule-1",
        runner=slow_ok,
    )
    assert t1["task_id"] == t2["task_id"]
    assert t1["status"] == "running"

    running = await mgr.list_tasks(status="running")
    assert len(running) == 1

    gate.set()
    await asyncio.sleep(0.05)

    done = await mgr.get_task(t1["task_id"])
    assert done is not None
    assert done["status"] == "succeeded"
    assert done["result"]["item_ids"] == ["a", "b"]

    # Failing task records error cleanly
    async def boom():
        raise ValueError("upstream timeout")

    tf = await mgr.submit(
        kind="source_fetch",
        target_id="src-1",
        target_name="知乎热榜",
        dedup_key="source_fetch:src-1",
        runner=boom,
    )
    await asyncio.sleep(0.05)
    failed = await mgr.get_task(tf["task_id"])
    assert failed is not None
    assert failed["status"] == "failed"
    assert "upstream timeout" in (failed["error"] or "")


@pytest.mark.asyncio
async def test_rag_backfill_async_202_and_tasks_endpoint():
    headers = {settings.API_KEY_HEADER: settings.API_KEYS[0]} if settings.API_KEYS else {}

    with patch("app.api.rag.rag_service.backfill_missing_embeddings", new=AsyncMock(return_value=7)):
        async with AsyncClient(app=app, base_url="http://test", headers=headers) as client:
            resp = await client.post("/api/v1/rag/backfill?limit=20")
            assert resp.status_code == 202
            body = resp.json()
            assert body["kind"] == "rag_backfill"
            assert body["status"] in ("running", "succeeded")
            tid = body["task_id"]

            await asyncio.sleep(0.05)

            poll = await client.get(f"/api/v1/tasks/{tid}")
            assert poll.status_code == 200
            pbody = poll.json()
            assert pbody["status"] == "succeeded"
            assert pbody["result"]["indexed"] == 7

            batch = await client.get(f"/api/v1/tasks?ids={tid}")
            assert batch.status_code == 200
            assert batch.json()["total"] == 1
