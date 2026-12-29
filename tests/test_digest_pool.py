"""综合图文资讯池与多媒体订阅隔离单元测试"""
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.main import app
from app.models.subscription import (
    SubscriptionTrack,
    SubscriptionType,
    classify_subscription_track,
    get_subscription_pool_id,
)


def test_subscription_track_classification_isolates_multimedia_and_utility():
    # 图文资讯池数据源
    assert classify_subscription_track("folo", {"folo_view": "articles"}) == SubscriptionTrack.POOL_SOURCE
    assert classify_subscription_track("folo", {"folo_view": "social"}) == SubscriptionTrack.POOL_SOURCE
    assert classify_subscription_track("folo", {"folo_view": "notifications"}) == SubscriptionTrack.POOL_SOURCE
    assert classify_subscription_track("rss", {"feed_url": "https://hnrss.org/frontpage"}) == SubscriptionTrack.POOL_SOURCE
    assert classify_subscription_track("lingowhale", {}) == SubscriptionTrack.POOL_SOURCE
    assert classify_subscription_track("news", {"source": "zhihu_hotlist"}) == SubscriptionTrack.POOL_SOURCE

    # 多媒体订阅另算（播客 / 视频 / 图集）
    assert classify_subscription_track("folo", {"folo_view": "audios"}) == SubscriptionTrack.MULTIMEDIA
    assert classify_subscription_track("folo", {"folo_view": 4}) == SubscriptionTrack.MULTIMEDIA
    assert classify_subscription_track("folo", {"folo_view": "videos"}) == SubscriptionTrack.MULTIMEDIA
    assert classify_subscription_track("folo", {"folo_view": "pictures"}) == SubscriptionTrack.MULTIMEDIA

    # 工具提醒另算
    assert classify_subscription_track("reminder", {}) == SubscriptionTrack.UTILITY
    assert classify_subscription_track("weather", {}) == SubscriptionTrack.UTILITY

    # 综合资讯池自身
    assert classify_subscription_track(SubscriptionType.DIGEST_POOL, {}) == SubscriptionTrack.POOL_AGGREGATOR

    # 即使误配 pool_id，多媒体与工具类也不允许入池
    assert get_subscription_pool_id({"type": "folo", "config": {"folo_view": "audios", "pool_id": "default"}}) == ""
    assert get_subscription_pool_id({"type": "reminder", "config": {"pool_id": "default"}}) == ""
    assert get_subscription_pool_id({"type": "rss", "config": {"pool_id": "default", "pool_role": "standalone"}}) == ""
    assert get_subscription_pool_id({"type": "rss", "config": {"pool_id": "default"}}) == "default"


def test_flatten_lingowhale_dailies_to_items():
    from app.services.content_fetcher import flatten_lingowhale_dailies_to_items

    dailies = [{
        "daily_id": "daily-1",
        "title": "12-29 专属日报",
        "published_at": 1798500000,
        "theme_groups": [{
            "theme": "AI 与大模型",
            "entries": [{
                "entry_id": "ent-1",
                "title": "短标题",
                "full_title": "Qwen 新模型开源发布",
                "content": "一句话速览",
                "full_content": "完整正文段落内容",
                "content_html": "<p>完整正文 HTML</p>",
                "orig_url": "https://example.com/qwen-release?utm_source=lw",
                "url": "https://lingowhale.com/reader/web/ent-1",
                "author": "量子位",
                "viewpoints": ["支持超长上下文", "推理速度提升 40%"],
                "image": "https://cdn.example.com/1.jpg",
            }],
        }],
    }]

    flat = flatten_lingowhale_dailies_to_items(dailies, source_name="语鲸日报")
    assert len(flat) == 1
    it = flat[0]
    assert it["title"] == "Qwen 新模型开源发布"
    assert it["url"] == "https://example.com/qwen-release?utm_source=lw"
    assert it["fallback_url"] == "https://lingowhale.com/reader/web/ent-1"
    assert it["content"] == "完整正文段落内容"
    assert it["content_html"] == "<p>完整正文 HTML</p>"
    assert it["category"] == "AI 与大模型"
    assert it["viewpoints"] == ["支持超长上下文", "推理速度提升 40%"]
    assert it["lingowhale_entry_id"] == "ent-1"


def test_apply_balanced_digest_enforces_source_limits():
    from app.services.dedup_service import apply_balanced_digest

    items = [
        {"title": f"社媒-{i}", "origin_sub_name": "folo 社媒", "ai_score": 9.0 - i * 0.1}
        for i in range(6)
    ] + [
        {"title": "V2EX 热议", "origin_sub_name": "V2EX 热门技术", "ai_score": 7.5},
        {"title": "知乎热榜", "origin_sub_name": "知乎热榜", "ai_score": 7.4},
    ]
    selected = apply_balanced_digest(items, max_items=5, default_source_limit=2)
    titles = [x["title"] for x in selected]
    # folo 社媒最多入选 2 条，V2EX 与知乎不被挤出
    assert sum(1 for x in selected if x["origin_sub_name"] == "folo 社媒") == 2
    assert "V2EX 热议" in titles
    assert "知乎热榜" in titles
    assert len(selected) == 4


@pytest.mark.asyncio
async def test_process_digest_pool_cross_source_dedup_and_multimedia_skip():
    from app.services.subscription_service import SubscriptionService

    subs_store = {
        "pool-1": {
            "id": "pool-1",
            "name": "每日综合资讯池",
            "type": "digest_pool",
            "status": "active",
            "config": {"pool_id": "default", "dedup_seen": True},
        },
        "sub-rss": {
            "id": "sub-rss",
            "name": "V2EX",
            "type": "rss",
            "status": "active",
            "config": {"pool_id": "default", "feed_url": "https://example.com/v2ex.xml"},
        },
        "sub-lw": {
            "id": "sub-lw",
            "name": "语鲸日报",
            "type": "lingowhale",
            "status": "active",
            "config": {"pool_id": "default", "lingowhale_limit": 1},
        },
        "sub-folo": {
            "id": "sub-folo",
            "name": "folo文章",
            "type": "folo",
            "status": "active",
            "config": {"pool_id": "default", "folo_view": "articles"},
        },
        "sub-podcast": {
            "id": "sub-podcast",
            "name": "folo播客",
            "type": "folo",
            "status": "active",
            "config": {"pool_id": "default", "folo_view": "audios"},
        },
    }

    svc = SubscriptionService()

    async def fake_fetch_rss(feed_url, limit=10):
        return {
            "success": True,
            "items": [
                {"id": "v1", "title": "同一条重磅发布", "url": "https://example.com/news/1?utm_source=v2ex", "summary": "V2EX 短摘要"},
                {"id": "v2", "title": "V2EX 独有帖子", "url": "https://v2ex.com/t/999", "summary": "社区讨论"},
            ],
        }

    async def fake_fetch_lw(**kwargs):
        return {
            "success": True,
            "items": [{
                "daily_id": "d1",
                "theme_groups": [{
                    "theme": "AI",
                    "entries": [{
                        "entry_id": "lw-e1",
                        "title": "同一条重磅发布（语鲸版）",
                        "orig_url": "https://example.com/news/1",
                        "content": "语鲸补充的更完整背景与数据对比内容超过二十字",
                    }],
                }],
            }],
        }

    async def fake_folo_timeline(**kwargs):
        return {
            "success": True,
            "items": [
                {"entry_id": "f-e1", "title": "Folo 深度文章", "url": "https://example.com/folo-only", "summary": "长文"},
            ],
        }

    with patch("app.services.subscription_service.redis_client.get_all_subscription_ids", new=AsyncMock(return_value=list(subs_store.keys()))), \
         patch("app.services.subscription_service.redis_client.get_subscription_data", side_effect=lambda sid: subs_store.get(sid)), \
         patch("app.services.subscription_service.redis_client.set_subscription_status", new=AsyncMock()), \
         patch("app.services.subscription_service.redis_client.get_cache", new=AsyncMock(return_value={"ids": ["url:https://v2ex.com/t/999"]})), \
         patch("app.services.subscription_service.redis_client.set_cache", new=AsyncMock()), \
         patch("app.services.subscription_service.fetch_rss_feed", side_effect=fake_fetch_rss), \
         patch("app.services.subscription_service.fetch_lingowhale_daily_all", side_effect=fake_fetch_lw), \
         patch("app.services.subscription_service.enrich_lingowhale_items_fulltext", new=AsyncMock(return_value=0)), \
         patch.object(svc.content_fetcher, "fetch_folo_timeline", side_effect=fake_folo_timeline):
        res = await svc.process_subscription(dict(subs_store["pool-1"]))

    assert res["success"] is True
    assert res["needs_notification"] is True
    data = res["data"]
    # 播客不能进入池子
    assert "folo播客" not in data["source_stats"]
    assert set(data["source_stats"].keys()) == {"V2EX", "语鲸日报", "folo文章"}
    # https://example.com/news/1 在 V2EX 与语鲸间合并为 1 条；https://v2ex.com/t/999 被 pool_seen 过滤
    assert data["url_merged_count"] == 1
    titles = [it["title"] for it in data["items"]]
    assert len(titles) == 2
    merged_item = next(it for it in data["items"] if "news/1" in it["url"])
    assert set(merged_item["merged_sources"]) == {"语鲸日报", "V2EX"}
    assert [e["entry_id"] for e in data["all_folo_entries"]] == ["f-e1"]


@pytest.mark.asyncio
async def test_cron_skips_pooled_sources_but_keeps_multimedia_and_pool_running():
    from app.core.scheduler import Scheduler

    cron_entries = [
        {"subscription_id": "pool-1", "cron": "* * * * *", "data": {"id": "pool-1", "type": "digest_pool", "config": {"pool_id": "default"}}},
        {"subscription_id": "sub-rss", "cron": "* * * * *", "data": {"id": "sub-rss", "type": "rss", "config": {"pool_id": "default"}}},
        {"subscription_id": "sub-podcast", "cron": "* * * * *", "data": {"id": "sub-podcast", "type": "folo", "config": {"folo_view": "audios", "pool_id": "default"}}},
        {"subscription_id": "sub-rem", "cron": "* * * * *", "data": {"id": "sub-rem", "type": "reminder", "config": {"message": "喝水"}}},
    ]
    enqueued = []
    sched = Scheduler()
    with patch("app.core.scheduler.redis_client.get_all_cron_subscriptions", new=AsyncMock(return_value=cron_entries)), \
         patch("app.core.scheduler.redis_client.enqueue_subscription", new=AsyncMock(side_effect=lambda d: enqueued.append(d["id"]))), \
         patch("app.core.scheduler.redis_client.set_subscription_status", new=AsyncMock()):
        await sched.check_cron_triggers()

    # pooled rss skipped; pool aggregator + multimedia podcast + reminder all run
    assert enqueued == ["pool-1", "sub-podcast", "sub-rem"]


def test_pool_setup_api_binds_text_sources_only():
    subs_store = {
        "s-rss": {
            "id": "s-rss", "name": "V2EX", "type": "rss", "status": "active",
            "config": {"feed_url": "https://example.com/rss"}, "notification_method": "telegram",
            "cron_expression": "0 8 * * *",
        },
        "s-aud": {
            "id": "s-aud", "name": "folo播客", "type": "folo", "status": "active",
            "config": {"folo_view": "audios"}, "notification_method": "telegram",
            "cron_expression": "0 8 * * *",
        },
        "s-rem": {
            "id": "s-rem", "name": "提醒", "type": "reminder", "status": "active",
            "config": {"message": "hi"}, "notification_method": "telegram",
            "cron_expression": "0 8 * * *",
        },
    }
    saved = {}

    async def fake_save(sid, data):
        saved[sid] = data
        return True

    client = TestClient(app)
    headers = {settings.API_KEY_HEADER: settings.API_KEYS[0]} if settings.API_KEYS else {}
    with patch("app.api.subscriptions.redis_client.get_all_subscription_ids", new=AsyncMock(return_value=list(subs_store.keys()))), \
         patch("app.api.subscriptions.redis_client.get_subscription_data", side_effect=lambda sid: subs_store.get(sid)), \
         patch("app.api.subscriptions.redis_client.save_subscription_data", side_effect=fake_save), \
         patch("app.api.subscriptions.redis_client.save_cron_subscription", new=AsyncMock()), \
         patch("app.api.subscriptions.redis_client.set_subscription_status", new=AsyncMock()):
        resp = client.post("/api/v1/subscriptions/pool/setup", json={"pool_id": "default", "trigger_now": False}, headers=headers)

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["success"] is True
    assert [x["id"] for x in body["bound_sources"]] == ["s-rss"]
    assert [x["id"] for x in body["skipped_multimedia"]] == ["s-aud"]
    assert [x["id"] for x in body["skipped_utility"]] == ["s-rem"]
    assert saved["s-rss"]["config"]["pool_id"] == "default"
    assert body["pool_subscription"]["type"] == "digest_pool"
