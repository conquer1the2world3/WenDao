"""Phase 1 unit & integration tests: ContentItem, dual-tier LLM, JSON repair, dedup, Pass-1 scoring."""

from unittest.mock import AsyncMock, patch
import pytest
from pydantic import ValidationError

from app.core.config import settings
from app.core.scheduler import Scheduler
from app.models.content import ContentAnalysis, ContentItem, normalize_items
from app.services.ai_service import AIService
from app.services.ai_utils import (
    is_ollama_endpoint,
    parse_json_response,
    select_content,
)
from app.services.dedup_service import (
    deduplicate_items_by_url,
    filter_and_rank_items,
    filter_unseen_items,
    normalize_url,
)
from app.services.notification_service import NotificationService, _build_folo_message_text
from app.services.subscription_service import SubscriptionService


class TestContentModels:
    def test_content_analysis_validation(self):
        ok = ContentAnalysis(score="8.567", reason="重要发布", summary="摘要", tags="AI, 开源")
        assert ok.score == 8.57
        assert ok.tags == ["AI", "开源"]

        with pytest.raises(ValidationError):
            ContentAnalysis(score=12.0)
        with pytest.raises(ValidationError):
            ContentAnalysis(score=-1.0)
        with pytest.raises(ValidationError):
            ContentAnalysis(score=float("nan"))

    def test_legacy_dict_roundtrip_preserves_fields(self):
        rss_raw = {
            "id": "r1",
            "title": "RSS Post",
            "link": "https://example.com/rss-1",
            "summary": "Body",
            "author": "alice",
        }
        ci = ContentItem.from_legacy_dict(rss_raw, source_type="rss")
        assert ci.url == "https://example.com/rss-1"
        ci.analysis = ContentAnalysis(score=8.5, reason="高价值", summary="要点", tags=["tech"])
        back = ci.to_legacy_dict()
        assert back["url"] == "https://example.com/rss-1"
        assert back["link"] == "https://example.com/rss-1"
        assert back["ai_score"] == 8.5
        assert back["ai_tags"] == ["tech"]

        folo_raw = {
            "entry_id": "f1",
            "title": "Folo Article",
            "url": "https://blog.example.com/a",
            "content_html": "<p>Full</p>",
            "images": ["https://img.example.com/1.png"],
        }
        items = normalize_items([folo_raw], source_type="folo")
        out = items[0].to_legacy_dict()
        assert out["entry_id"] == "f1"
        assert out["content_html"] == "<p>Full</p>"
        assert out["images"] == ["https://img.example.com/1.png"]


class TestAiUtils:
    def test_parse_json_response_five_strategies(self):
        # 1. Direct
        assert parse_json_response('{"score": 8}') == {"score": 8}
        # 2. ```json fence
        assert parse_json_response('分析如下：\n```json\n{"score": 7.5, "reason": "ok"}\n```')["score"] == 7.5
        # 3. Generic fence
        assert parse_json_response('```\n{"score": 6}\n```')["score"] == 6
        # 4. raw_decode immune to prose braces {0-10} and <think> tags
        messy = '<think>评分范围是 {0-10}，应该给 9 分</think>\n评分范围 {0-10}，结果：{"score": 9, "reason": "重磅"} 仅供参考'
        parsed = parse_json_response(messy)
        assert parsed == {"score": 9, "reason": "重磅"}

        with pytest.raises(ValueError):
            parse_json_response("完全没有 JSON")

    def test_select_content_head_middle_tail_preserves_conclusion(self):
        head = "HEAD_MARKER " + ("A" * 600)
        mid = " MIDDLE_MARKER " + ("B" * 600)
        tail = " " + ("C" * 600) + " TAIL_CONCLUSION"
        text = head + mid + tail

        sampled = select_content(text, max_chars=300, sampling="head-middle-tail")
        assert "HEAD_MARKER" in sampled
        assert "TAIL_CONCLUSION" in sampled
        assert "[开头节选]" in sampled and "[结尾节选]" in sampled
        assert len(sampled) <= 320

        prefix = select_content(text, max_chars=100, sampling="prefix")
        assert prefix.startswith("HEAD_MARKER")
        assert len(prefix) == 100

    def test_is_ollama_endpoint_distinguishes_local_vllm_or_llama_cpp(self):
        assert is_ollama_endpoint("http://192.168.1.100:11434/v1/", "ollama") is True
        assert is_ollama_endpoint("http://127.0.0.1:11434/v1", "") is True
        # Fast MoE local OpenAI endpoint on port 8090 must NOT be treated as Ollama
        assert is_ollama_endpoint("http://127.0.0.1:8090/v1", "local") is False
        assert is_ollama_endpoint("http://127.0.0.1:8090/v1", "ollama") is False


class TestDedupAndRanking:
    def test_normalize_url_strips_tracking_and_default_ports(self):
        u1 = "HTTPS://Example.COM:443/post/123/?utm_source=twitter&fbclid=abc&b=2&a=1#comments"
        u2 = "https://example.com/post/123?a=1&b=2&gclid=xyz&spm=100"
        assert normalize_url(u1) == normalize_url(u2)
        assert normalize_url(u1) == "https://example.com/post/123?a=1&b=2"

    def test_deduplicate_items_by_url_merges_richest_and_metadata(self):
        items = [
            {
                "title": "OpenAI 发布新模型",
                "url": "https://news.example.com/a?utm_source=rss",
                "summary": "简短摘要",
                "feed_title": "源A",
                "image": "https://img/1.jpg",
            },
            {
                "title": "OpenAI 发布新模型（转载）",
                "url": "https://news.example.com/a/?fbclid=999",
                "summary": "这是一段更详细、信息量更丰富的正文内容，包含了性能基准与发布时间细节。",
                "feed_title": "源B",
                "hot": "500万热度",
            },
            {
                "title": "完全不同的新闻",
                "url": "https://news.example.com/b",
                "summary": "另一件事",
                "feed_title": "源A",
            },
        ]
        snapshot = [dict(x) for x in items]
        deduped = deduplicate_items_by_url(items)
        # Does not mutate input
        assert items == snapshot
        assert len(deduped) == 2
        merged = deduped[0]
        assert "更详细" in merged["summary"]
        assert merged["image"] == "https://img/1.jpg"
        assert merged["hot"] == "500万热度"
        assert set(merged["merged_sources"]) == {"源A", "源B"}

    def test_filter_and_rank_items_threshold_and_cap(self):
        items = [
            {"title": "Low", "ai_score": 4.0},
            {"title": "High", "ai_score": 9.2},
            {"title": "Mid", "ai_score": 7.5},
            {"title": "Unscored", "ai_score": None},
            {"title": "Top", "ai_score": 8.8},
        ]
        selected, stats = filter_and_rank_items(items, score_threshold=7.0, max_items=2)
        assert [it["title"] for it in selected] == ["High", "Top"]
        assert stats == {"raw_total": 5, "after_threshold": 4, "selected": 2, "filtered_out": 3}

    @pytest.mark.asyncio
    async def test_filter_unseen_items_with_redis_cache(self):
        items = [{"id": "1", "title": "A"}, {"id": "2", "title": "B"}]
        with patch("app.services.dedup_service.redis_client.get_cache", new_callable=AsyncMock, return_value={"ids": ["1"]}), \
             patch("app.services.dedup_service.redis_client.set_cache", new_callable=AsyncMock) as mock_set:
            unseen = await filter_unseen_items("sub1", items, key_suffix="zhihu_seen", id_extractor=lambda x: x["id"])
        assert len(unseen) == 1
        assert unseen[0]["id"] == "2"
        mock_set.assert_awaited_once()


class TestDualTierLlmAndPass1Scoring:
    def test_dual_tier_config_resolution(self):
        with patch.object(settings, "OPENAI_BASE_URL", "http://127.0.0.1:11434/v1"), \
             patch.object(settings, "OPENAI_MODEL", "qwen3.5:9b"), \
             patch.object(settings, "OPENAI_API_KEY", "ollama"), \
             patch.object(settings, "SCORING_MODEL", "qwen3.5:9b"), \
             patch.object(settings, "SCORING_THINK", False), \
             patch.object(settings, "ENRICH_BASE_URL", "http://127.0.0.1:8090/v1"), \
             patch.object(settings, "ENRICH_MODEL", "qwen4-35b-a3b"), \
             patch.object(settings, "ENRICH_API_KEY", "local"):
            sc = AIService._resolve_tier_config("scoring")
            en = AIService._resolve_tier_config("enrich")
            assert sc["model"] == "qwen3.5:9b"
            assert sc["think"] is False
            assert en["base_url"] == "http://127.0.0.1:8090/v1"
            assert en["model"] == "qwen4-35b-a3b"
            assert en["is_fallback_eligible"] is True

    @pytest.mark.asyncio
    async def test_enrich_tier_falls_back_to_default_on_failure(self):
        svc = AIService()
        calls = []

        async def fake_invoke(**kwargs):
            calls.append((kwargs["base_url"], kwargs["model"]))
            if kwargs["base_url"] == "http://127.0.0.1:8090/v1":
                return {"success": False, "error": "connection refused"}
            return {"success": True, "content": "回退成功"}

        with patch.object(settings, "OPENAI_BASE_URL", "http://127.0.0.1:11434/v1"), \
             patch.object(settings, "OPENAI_MODEL", "qwen3.5:9b"), \
             patch.object(settings, "OPENAI_API_KEY", "ollama"), \
             patch.object(settings, "ENRICH_BASE_URL", "http://127.0.0.1:8090/v1"), \
             patch.object(settings, "ENRICH_MODEL", "qwen4-35b-a3b"), \
             patch.object(settings, "ENRICH_API_KEY", "local"), \
             patch.object(svc, "_invoke_llm_endpoint", side_effect=fake_invoke):
            res = await svc.call_openai_api("hello", tier="enrich")

        assert res["success"] is True
        assert res["content"] == "回退成功"
        assert calls == [
            ("http://127.0.0.1:8090/v1", "qwen4-35b-a3b"),
            ("http://127.0.0.1:11434/v1", "qwen3.5:9b"),
        ]

    @pytest.mark.asyncio
    async def test_complete_json_repairs_invalid_output_once(self):
        svc = AIService()
        responses = [
            {"success": True, "content": '{"score": 99, "reason": "超范围"}'},
            {"success": True, "content": '{"score": 8.5, "reason": "修正后有效", "summary": "要点", "tags": ["AI"]}'},
        ]
        with patch.object(svc, "call_openai_api", new_callable=AsyncMock, side_effect=responses) as mock_call:
            model, err = await svc.complete_json("score this", ContentAnalysis, tier="scoring")

        assert err is None
        assert model is not None
        assert model.score == 8.5
        assert mock_call.await_count == 2
        assert mock_call.await_args_list[1].kwargs["temperature"] == 0.0

    @pytest.mark.asyncio
    async def test_analyze_items_degrades_single_failure_gracefully(self):
        svc = AIService()
        items = [{"title": "Good News", "summary": "Detail"}, {"title": "Broken", "summary": "Detail"}]

        async def fake_complete(prompt, schema, **kwargs):
            if "Good News" in prompt:
                return ContentAnalysis(score=8.5, reason="重要", summary="摘要", tags=["AI"]), None
            return None, "parse error"

        with patch.object(svc, "complete_json", side_effect=fake_complete):
            scored = await svc.analyze_items(items, source_name="Test RSS", concurrency=2)

        assert scored[0]["ai_score"] == 8.5
        assert scored[0]["ai_tags"] == ["AI"]
        assert scored[1]["ai_score"] is None
        assert scored[1]["ai_reason"] == "Analysis failed"


class TestSchedulerAndNotificationPhase1Integration:
    @pytest.mark.asyncio
    async def test_scheduler_scores_filters_caps_and_notifies(self):
        sched = Scheduler()
        sub = {
            "id": "sub-score-1",
            "name": "AI RSS",
            "type": "rss",
            "notification_method": "telegram",
            "ai_style": "normal",
            "config": {
                "feed_url": "https://example.com/feed.xml",
                "score_threshold": 7.0,
                "max_items": 2,
            },
        }
        raw_items = [
            {"title": "Low", "url": "https://e/1", "summary": "s1"},
            {"title": "High", "url": "https://e/2", "summary": "s2"},
            {"title": "Mid", "url": "https://e/3", "summary": "s3"},
            {"title": "Top", "url": "https://e/4", "summary": "s4"},
        ]
        scored_items = [
            {**raw_items[0], "ai_score": 4.0, "ai_reason": "水帖"},
            {**raw_items[1], "ai_score": 9.0, "ai_reason": "重大发布"},
            {**raw_items[2], "ai_score": 7.5, "ai_reason": "值得关注"},
            {**raw_items[3], "ai_score": 8.5, "ai_reason": "深度分析"},
        ]

        with patch("app.core.scheduler.redis_client.get_retry_count", new_callable=AsyncMock, return_value=0), \
             patch("app.core.scheduler.redis_client.clear_retry_count", new_callable=AsyncMock), \
             patch("app.core.scheduler.redis_client.set_subscription_status", new_callable=AsyncMock), \
             patch("app.core.scheduler.redis_client.enqueue_notification", new_callable=AsyncMock) as mock_enq, \
             patch.object(
                 sched.subscription_service,
                 "process_subscription",
                 new_callable=AsyncMock,
                 return_value={"success": True, "needs_notification": True, "data": {"source": "AI RSS", "total": 4, "items": raw_items}},
             ), \
             patch.object(sched.ai_service, "analyze_items", new_callable=AsyncMock, return_value=scored_items) as mock_score, \
             patch.object(sched.ai_service, "generate_notification_content", new_callable=AsyncMock, return_value={"success": True, "content": "今日精选摘要"}):
            await sched.process_subscription(sub)

        mock_score.assert_awaited_once()
        enqueued = mock_enq.await_args.args[0]
        payload = enqueued["data"]
        assert payload["raw_total"] == 4
        assert payload["total"] == 2
        assert payload["filtered_out"] == 2
        assert [it["title"] for it in payload["items"]] == ["High", "Top"]

        # Verify Telegraph & Telegram render selection metadata
        notif = NotificationService()
        nodes = notif._build_content_item_nodes(payload["items"], is_folo=False)
        rendered_text = str(nodes)
        assert "评分: 9.0/10" in rendered_text
        folo_msg = _build_folo_message_text("AI RSS", 2, "摘要", "https://telegra.ph/x", raw_total=4)
        assert "从 <b>4</b> 条中精选 <b>2</b> 条" in folo_msg

    @pytest.mark.asyncio
    async def test_scheduler_skips_notification_when_all_filtered_out(self):
        sched = Scheduler()
        sub = {
            "id": "sub-score-empty",
            "name": "Strict RSS",
            "type": "rss",
            "notification_method": "telegram",
            "config": {"score_threshold": 8.0},
        }
        raw_items = [{"title": "Noise", "url": "https://e/1", "summary": "meh"}]
        scored_items = [{**raw_items[0], "ai_score": 3.0, "ai_reason": "水帖"}]

        with patch("app.core.scheduler.redis_client.get_retry_count", new_callable=AsyncMock, return_value=0), \
             patch("app.core.scheduler.redis_client.clear_retry_count", new_callable=AsyncMock), \
             patch("app.core.scheduler.redis_client.set_subscription_status", new_callable=AsyncMock), \
             patch("app.core.scheduler.redis_client.enqueue_notification", new_callable=AsyncMock) as mock_enq, \
             patch.object(
                 sched.subscription_service,
                 "process_subscription",
                 new_callable=AsyncMock,
                 return_value={"success": True, "needs_notification": True, "data": {"source": "Strict RSS", "total": 1, "items": raw_items}},
             ), \
             patch.object(sched.ai_service, "analyze_items", new_callable=AsyncMock, return_value=scored_items), \
             patch.object(sched.ai_service, "generate_notification_content", new_callable=AsyncMock) as mock_gen:
            await sched.process_subscription(sub)

        mock_gen.assert_not_awaited()
        mock_enq.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_zhihu_optional_seen_dedup_suppresses_duplicates(self):
        svc = SubscriptionService()
        mock_fetch = {
            "success": True,
            "items": [
                {"title": "旧热点", "url": "https://www.zhihu.com/question/1?utm_source=a", "summary": "s"},
                {"title": "旧热点重复", "url": "https://www.zhihu.com/question/1", "summary": "s longer"},
            ],
        }
        with patch.object(svc.content_fetcher, "fetch_zhihu_hotlist", new_callable=AsyncMock, return_value=mock_fetch), \
             patch("app.services.dedup_service.redis_client.get_cache", new_callable=AsyncMock, return_value={"ids": ["https://www.zhihu.com/question/1"]}), \
             patch("app.services.dedup_service.redis_client.set_cache", new_callable=AsyncMock):
            res = await svc._process_zhihu_hotlist({"id": "z1", "config": {"dedup_seen": True}})

        assert res["success"] is True
        assert res["needs_notification"] is False
        assert res["data"]["total"] == 0
