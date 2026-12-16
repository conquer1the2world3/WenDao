"""Phase 2 tests: Profiles, Union-Find topic dedup, balanced quotas, RAG history_search, Pass-2 enrichment, extractors."""

import json
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from app.services.ai_service import AIService, BaseBlocksOutput, EnrichedBlockOutput, ToolBlockOutput
from app.services.content_fetcher import _parse_retry_after
from app.services.dedup_service import (
    TopicDedupResult,
    apply_balanced_digest,
    deduplicate_items_by_topic,
)
from app.services.extractors import extract_article_text, extract_text_from_html
from app.services.notification_service import NotificationService
from app.services.profile_registry import ProfileError, ProfileRegistry, profile_registry
from app.services.rag_service import RAGService


class TestProfileRegistry:
    def test_loads_all_five_builtin_profiles_and_resolves_defaults(self):
        reg = ProfileRegistry().load()
        assert set(reg.list_ids()) == {"zhihu", "rss-tech", "folo-article", "folo-social", "lingowhale"}

        assert reg.resolve_for_subscription("news", {"source": "zhihu_hotlist"}).id == "zhihu"
        assert reg.resolve_for_subscription("news", {"source": "lingowhale_daily"}).id == "lingowhale"
        assert reg.resolve_for_subscription("rss", {}).id == "rss-tech"
        assert reg.resolve_for_subscription("folo", {}, folo_view_category="article").id == "folo-article"
        assert reg.resolve_for_subscription("folo", {}, folo_view_category="social").id == "folo-social"
        # Explicit config.profile overrides default
        assert reg.resolve_for_subscription("rss", {"profile": "folo-article"}).id == "folo-article"

    def test_rejects_path_traversal_and_multiple_primary_blocks(self, tmp_path):
        # Path traversal attempt
        pdir = tmp_path / "bad-profile"
        pdir.mkdir()
        (pdir / "profile.json").write_text(
            json.dumps({
                "id": "bad-profile",
                "name": "Bad",
                "match_file": "../escape.md",
                "analysis_file": "analysis.md",
                "enrichment_file": "enrichment.md",
                "blocks": [{"id": "summary", "title": "S", "required": True, "primary": True}],
            }),
            encoding="utf-8",
        )
        (tmp_path / "escape.md").write_text("secret", encoding="utf-8")
        with pytest.raises(ProfileError, match="escapes profile directory"):
            ProfileRegistry(tmp_path).load()

        # Multiple primary blocks
        pdir2 = tmp_path / "dup-primary"
        pdir2.mkdir()
        (pdir / "profile.json").unlink()
        for fname in ("match.md", "analysis.md", "enrichment.md"):
            (pdir2 / fname).write_text("ok", encoding="utf-8")
        (pdir2 / "profile.json").write_text(
            json.dumps({
                "id": "dup-primary",
                "name": "Dup",
                "blocks": [
                    {"id": "a", "title": "A", "required": True, "primary": True},
                    {"id": "b", "title": "B", "required": True, "primary": True},
                ],
            }),
            encoding="utf-8",
        )
        with pytest.raises(ProfileError, match="primary blocks"):
            ProfileRegistry(tmp_path).load()


class TestTopicDedupAndBalancedDigest:
    @pytest.mark.asyncio
    async def test_union_find_merges_transitive_topic_groups_keeping_highest_score(self):
        items = [
            {"title": "GPT-5 发布", "summary": "基础新闻", "ai_score": 7.5, "feed_title": "源A"},
            {"title": "OpenAI 正式推出 GPT-5", "summary": "详细技术参数与基准数据公布", "ai_score": 9.2, "feed_title": "源B"},
            {"title": "GPT-5 评测出炉", "summary": "社区实测性能大幅提升", "ai_score": 8.0, "feed_title": "源C"},
            {"title": "Linux 7.0 内核发布", "summary": "独立事件", "ai_score": 8.5, "feed_title": "源D"},
        ]
        ai = MagicMock()
        # Overlapping transitive pairs [0, 1] and [1, 2] must collapse into one cluster {0, 1, 2}
        ai.complete_json = AsyncMock(return_value=(TopicDedupResult(duplicates=[[0, 1], [1, 2]]), None))

        merged = await deduplicate_items_by_topic(items, ai)
        assert len(merged) == 2
        assert merged[0]["title"] == "OpenAI 正式推出 GPT-5"
        assert merged[0]["ai_score"] == 9.2
        assert set(merged[0]["merged_sources"]) == {"源A", "源B", "源C"}
        assert merged[1]["title"] == "Linux 7.0 内核发布"

    @pytest.mark.asyncio
    async def test_topic_dedup_degrades_gracefully_on_ai_error(self):
        items = [{"title": f"News {i}", "summary": "s"} for i in range(4)]
        ai = MagicMock()
        ai.complete_json = AsyncMock(return_value=(None, "timeout"))
        out = await deduplicate_items_by_topic(items, ai)
        assert len(out) == 4

    def test_apply_balanced_digest_enforces_category_quotas(self):
        items = [
            {"title": "AI-1", "ai_tags": ["AI"]},
            {"title": "AI-2", "ai_tags": ["AI"]},
            {"title": "AI-3", "ai_tags": ["AI"]},
            {"title": "Fin-1", "ai_tags": ["Finance"]},
            {"title": "Fin-2", "ai_tags": ["Finance"]},
            {"title": "Sec-1", "ai_tags": ["Security"]},
        ]
        selected = apply_balanced_digest(
            items,
            max_items=4,
            category_limits={"ai": 2, "finance": 1},
            default_category_limit=1,
        )
        assert [it["title"] for it in selected] == ["AI-1", "AI-2", "Fin-1", "Sec-1"]


class TestRagUpgradesAndHistorySearch:
    @pytest.mark.asyncio
    async def test_dual_path_recall_finds_pure_bm25_keyword_match(self):
        rag = RAGService()
        now = datetime.now().isoformat()
        # Doc 1 has orthogonal vector (cosine=0) but exact keyword match "DeepSeek-R2"
        rag.embeddings = {"h1": [1.0, 0.0], "h2": [0.0, 1.0]}
        rag.metadata = {
            "h1": {"source": "科技RSS", "ai_summary": "DeepSeek-R2 发布技术报告", "created_at": now, "search_text": "科技RSS DeepSeek-R2 发布技术报告", "urls": ["https://e.com/1"]},
            "h2": {"source": "知乎热榜", "ai_summary": "天气晴朗适合出行", "created_at": now, "search_text": "知乎热榜 天气晴朗适合出行", "urls": ["https://e.com/2"]},
        }
        rag._rebuild_bm25()
        rag._bm25_dirty = False
        rag.initialized = True

        # Query vector orthogonal to h1 ([0, 1]) yet BM25 recalls h1 independently!
        hits = rag._collect_hybrid_candidates("DeepSeek-R2", [0.0, 1.0], top_k=2)
        hids = [h[1] for h in hits]
        assert "h1" in hids

    @pytest.mark.asyncio
    async def test_search_for_enrichment_excludes_current_url_and_prunes_expired(self):
        rag = RAGService()
        recent = (datetime.now() - timedelta(days=5)).isoformat()
        expired = (datetime.now() - timedelta(days=120)).isoformat()
        rag.embeddings = {"h_recent": [1.0], "h_same_url": [1.0], "h_old": [1.0]}
        rag.metadata = {
            "h_recent": {"source": "AI RSS", "ai_summary": "Qwen4 架构曝光", "created_at": recent, "search_text": "Qwen4 架构曝光", "urls": ["https://example.com/prev"]},
            "h_same_url": {"source": "AI RSS", "ai_summary": "Qwen4 正式开源", "created_at": recent, "search_text": "Qwen4 正式开源", "urls": ["https://example.com/current"]},
            "h_old": {"source": "AI RSS", "ai_summary": "Qwen4 早期传闻", "created_at": expired, "search_text": "Qwen4 早期传闻", "urls": ["https://example.com/old"]},
        }
        rag._rebuild_bm25()
        rag._bm25_dirty = False

        results = await rag.search_for_enrichment(
            "Qwen4 开源", exclude_url="https://example.com/current?utm_source=x", days=90, top_k=3
        )
        assert [r["history_id"] for r in results] == ["h_recent"]

        with patch("app.services.rag_service.redis_client.redis", None):
            pruned = await rag.prune_expired_entries(max_age_days=90)
        assert pruned == 1
        assert "h_old" not in rag.embeddings


class TestPass2BlockEnrichmentAndExtractors:
    @pytest.mark.asyncio
    async def test_enrich_item_isolates_blocks_and_verifies_history_refs(self):
        profile = profile_registry.get("rss-tech")
        assert profile is not None
        svc = AIService()

        history_tool = AsyncMock(return_value=[
            {"history_id": "hist-ok-1", "date": "2026-12-01", "source": "AI RSS", "snippet": "此前发布了 Beta 版", "score": 0.9}
        ])

        async def fake_complete_json(prompt, schema, **kwargs):
            if schema is BaseBlocksOutput:
                # Base block call must NOT receive history evidence
                assert "hist-ok-1" not in prompt
                return BaseBlocksOutput(blocks=[
                    EnrichedBlockOutput(id="summary", content="正式发布 2.0 版本，推理提速 2 倍。"),
                    EnrichedBlockOutput(id="impact", content="显著降低本地部署门槛。"),
                ]), None
            if schema is ToolBlockOutput:
                assert "hist-ok-1" in prompt
                # Include one valid ref and one hallucinated ref
                return ToolBlockOutput(
                    content="此前在 2026-12-01 已推出 Beta 版本。",
                    history_refs=["hist-ok-1", "fake-hallucinated-id"],
                ), None
            raise AssertionError(schema)

        with patch.object(svc, "complete_json", side_effect=fake_complete_json):
            blocks = await svc.enrich_item(
                {"title": "模型 2.0 发布", "url": "https://example.com/2.0", "summary": "详细正文"},
                profile,
                history_tool=history_tool,
            )

        history_tool.assert_awaited_once()
        assert [b["id"] for b in blocks] == ["summary", "background", "impact"]
        bg = blocks[1]
        assert len(bg["refs"]) == 1
        assert bg["refs"][0]["history_id"] == "hist-ok-1"

        # Verify Telegraph renders score + enriched blocks BEFORE images and body
        notif = NotificationService()
        nodes = notif._build_content_item_nodes(
            [{
                "title": "模型 2.0",
                "url": "https://example.com/2.0",
                "image": "https://example.com/cover.png",
                "summary": "原始长正文内容",
                "ai_score": 9.1,
                "ai_reason": "重大发布",
                "enriched_blocks": blocks,
            }],
            is_folo=False,
        )
        rendered = str(nodes)
        assert "历史背景：" in rendered
        assert "2026-12-01 AI RSS" in rendered
        idx_score = next(i for i, n in enumerate(nodes) if "评分: 9.1/10" in str(n))
        idx_summary = next(i for i, n in enumerate(nodes) if "核心摘要：" in str(n))
        idx_bg = next(i for i, n in enumerate(nodes) if "历史背景：" in str(n))
        idx_img = next(i for i, n in enumerate(nodes) if n.get("tag") == "img")
        idx_body = next(i for i, n in enumerate(nodes) if "原始长正文内容" in str(n))
        assert idx_score < idx_summary < idx_bg < idx_img < idx_body

    @pytest.mark.asyncio
    async def test_extractor_strips_scripts_and_blocks_ssrf(self):
        sample_html = """
        <html><head><style>body{color:red}</style><script>alert(1)</script></head>
        <body><nav>Menu</nav><article><h1>Title</h1><p>First paragraph.</p><p>Second paragraph.</p></article>
        <footer>Copyright</footer></body></html>
        """
        text = extract_text_from_html(sample_html)
        assert "Title" in text
        assert "First paragraph." in text
        assert "alert(1)" not in text
        assert "Menu" not in text

        # SSRF blocked
        assert await extract_article_text("http://127.0.0.1:8000/secret") is None

        # Retry-After parsing
        assert _parse_retry_after("12", 1) == 12.0
        assert _parse_retry_after("999", 1) == 60.0
        assert _parse_retry_after(None, 2) == 30.0
