"""WenDao v2.0 integration & unit tests (PostgreSQL + pgvector + v2 API routes)."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

import pytest
from httpx import AsyncClient

from app.core.config import settings
from app.core.database import close_db, get_session_factory, init_db
from app.main import app
from app.models.v2 import (
    ContentCategory,
    DigestRule,
    Item,
    ItemSource,
    ProviderType,
    Source,
    infer_default_category,
)
from app.services.source_service import ingest_raw_items


class TestCategoryInference:
    def test_infer_default_category(self):
        assert infer_default_category("zhihu", {}) == "news"
        assert infer_default_category("lingowhale", {}) == "news"
        assert infer_default_category("rss", {}) == "news"
        assert infer_default_category("folo", {"folo_view": "social"}) == "news"
        assert infer_default_category("folo", {"folo_view": "notifications"}) == "news"
        assert infer_default_category("folo", {"folo_view": "articles"}) == "article"
        assert infer_default_category("folo", {"folo_view": "audios"}) == "podcast"
        assert infer_default_category("folo", {"folo_view": "videos"}) == "media"
        assert infer_default_category("reminder", {}) == "reminder"


@pytest.mark.asyncio
async def test_deprecated_v1_routes_removed():
    async with AsyncClient(app=app, base_url="http://test") as client:
        r1 = await client.get("/api/v1/subscriptions/")
        r2 = await client.get("/api/v1/history/")
        assert r1.status_code == 404
        assert r2.status_code == 404


@pytest.mark.asyncio
async def test_v2_health_reports_postgres_and_pgvector():
    try:
        with patch("app.api.health.redis_client") as mock_redis:
            mock_redis.redis = AsyncMock()
            mock_redis.redis.ping = AsyncMock(return_value=True)
            mock_redis.redis.llen = AsyncMock(return_value=0)
            async with AsyncClient(app=app, base_url="http://test") as client:
                resp = await client.get("/api/v1/health/")
                assert resp.status_code == 200
                data = resp.json()
                assert data["version"] == "2.0.0"
                assert data["postgres_connected"] is True
                assert data["pgvector_enabled"] is True
    finally:
        await close_db()


@pytest.mark.asyncio
async def test_cross_category_dedup_and_v2_crud_flow():
    await init_db()
    factory = get_session_factory()
    unique_slug = uuid.uuid4().hex[:10]
    shared_url = f"https://example.com/shared-{unique_slug}?utm_source=twitter"
    clean_url = f"https://example.com/shared-{unique_slug}"

    created_source_ids = []
    created_rule_id = None
    created_item_id = None

    headers = {settings.API_KEY_HEADER: settings.API_KEYS[0]} if settings.API_KEYS else {}

    try:
        async with AsyncClient(app=app, base_url="http://test", headers=headers) as client:
            if settings.API_KEYS:
                unauth = await AsyncClient(app=app, base_url="http://test").get("/api/v1/sources")
                assert unauth.status_code == 401
                assert unauth.json()["code"] == "UNAUTHORIZED"

            # 1. Create a news source and an article source
            s_news = await client.post(
                "/api/v1/sources",
                json={"name": f"test-news-{unique_slug}", "provider": "rss", "fetch_config": {"feed_url": "https://example.com/rss"}},
            )
            assert s_news.status_code == 201
            assert s_news.json()["category"] == "news"
            created_source_ids.append(s_news.json()["id"])

            s_art = await client.post(
                "/api/v1/sources",
                json={"name": f"test-art-{unique_slug}", "provider": "folo", "fetch_config": {"folo_view": "articles"}},
            )
            assert s_art.status_code == 201
            assert s_art.json()["category"] == "article"
            created_source_ids.append(s_art.json()["id"])

            # 2. Ingest same canonical URL from both news & article sources -> should merge into 1 Item with 2 sources!
            async with factory() as sess:
                src_news_obj = await sess.get(Source, uuid.UUID(created_source_ids[0]))
                src_art_obj = await sess.get(Source, uuid.UUID(created_source_ids[1]))
                ins1, mrg1, items1 = await ingest_raw_items(
                    sess,
                    src_news_obj,
                    [{"title": f"Shared Story {unique_slug}", "summary": "Short blurb", "url": shared_url}],
                )
                assert ins1 == 1 and mrg1 == 0
                ins2, mrg2, items2 = await ingest_raw_items(
                    sess,
                    src_art_obj,
                    [{"title": f"Shared Story {unique_slug}", "summary": "Much longer article summary content here.", "content": "Full deep text body", "url": clean_url}],
                )
                assert ins2 == 0 and mrg2 == 1
                await sess.commit()
                created_item_id = str(items1[0].id)

            # 3. Query /api/v1/items?q=... and verify merged_count == 2
            list_resp = await client.get(f"/api/v1/items?q={unique_slug}")
            assert list_resp.status_code == 200
            body = list_resp.json()
            assert body["total"] == 1
            item_json = body["items"][0]
            assert item_json["id"] == created_item_id
            assert item_json["merged_count"] == 2
            assert item_json["has_full_content"] is True

            # 4. Detail, patch, stats, and batch-read
            det_resp = await client.get(f"/api/v1/items/{created_item_id}")
            assert det_resp.status_code == 200
            assert det_resp.json()["content"] == "Full deep text body"

            patch_resp = await client.patch(f"/api/v1/items/{created_item_id}", json={"is_read": True, "is_starred": True})
            assert patch_resp.status_code == 200
            assert patch_resp.json()["is_read"] is True
            assert patch_resp.json()["is_starred"] is True

            stats_resp = await client.get("/api/v1/items/stats")
            assert stats_resp.status_code == 200
            assert "by_category" in stats_resp.json()

            # 5. DigestRule CRUD
            rule_resp = await client.post(
                "/api/v1/digests/rules",
                json={"name": f"test-rule-{unique_slug}", "category": "news", "ai_style": "concise"},
            )
            assert rule_resp.status_code == 201
            created_rule_id = rule_resp.json()["id"]

            # 6. RAG stats
            rag_stats = await client.get("/api/v1/rag/stats")
            assert rag_stats.status_code == 200
            assert rag_stats.json()["embedding_dim"] == 4096

            # 7. Presets endpoint
            presets_resp = await client.get("/api/v1/sources/presets?q=AI")
            assert presets_resp.status_code == 200
            assert presets_resp.json()["total"] >= 1
    finally:
        # Clean up test records from PostgreSQL
        async with factory() as sess:
            if created_item_id:
                it = await sess.get(Item, uuid.UUID(created_item_id))
                if it:
                    await sess.delete(it)
            for sid in created_source_ids:
                s = await sess.get(Source, uuid.UUID(sid))
                if s:
                    await sess.delete(s)
            if created_rule_id:
                r = await sess.get(DigestRule, uuid.UUID(created_rule_id))
                if r:
                    await sess.delete(r)
            await sess.commit()
        await close_db()
