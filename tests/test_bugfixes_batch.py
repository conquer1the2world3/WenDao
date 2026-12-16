"""Regression tests for the 7 user-reported bugfixes & UX optimizations."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest


# ---------------------------------------------------------------------------
# 1. Folo article image order & no duplicate top images & text_limit img cutoff
# ---------------------------------------------------------------------------


def test_telegraph_html_splits_inline_img_out_of_paragraph_and_respects_text_limit():
    from app.services.telegraph_html import html_to_telegraph_nodes, nodes_have_img

    html = (
        "<p>第一段文字。<img src='https://img.example.com/1.webp'>第一段后半。</p>"
        "<figure><img src='https://img.example.com/2.webp'></figure>"
        "<p>最后一段文字。</p>"
    )
    nodes = html_to_telegraph_nodes(html)
    # No <p> may contain an <img> directly (Telegraph hoists <img> inside <p> to the bottom)
    for n in nodes:
        if n["tag"] == "p":
            assert not any(isinstance(c, dict) and c.get("tag") == "img" for c in n.get("children", []))

    assert [n["tag"] for n in nodes] == ["p", "figure", "p", "figure", "p"]
    assert nodes[0]["children"] == ["第一段文字。"]
    assert nodes[1]["children"][0]["attrs"]["src"] == "https://img.example.com/1.webp"
    assert nodes[2]["children"] == ["第一段后半。"]
    assert nodes[3]["children"][0]["attrs"]["src"] == "https://img.example.com/2.webp"
    assert nodes[4]["children"] == ["最后一段文字。"]
    assert nodes_have_img(nodes) is True

    # text_limit cutoff must stop emitting trailing images
    clipped = html_to_telegraph_nodes(
        "<p>1234567890</p><figure><img src='https://img.example.com/after.jpg'></figure>",
        text_limit=5,
    )
    assert not nodes_have_img(clipped)


def test_folo_article_does_not_dump_duplicate_images_when_figure_has_img():
    from app.services.notification_service import NotificationService

    svc = NotificationService()
    item = {
        "title": "Xperia 1 VIII 评测",
        "url": "https://ivonblog.com/posts/xperia/",
        "author": "Ivon",
        "images": [
            "https://static.ivonblog.com/1.webp",
            "https://static.ivonblog.com/2.webp",
        ],
        "content_html": (
            "<p>开篇段落</p>"
            "<figure><img src='https://static.ivonblog.com/1.webp'></figure>"
            "<p>中段文字<img src='https://static.ivonblog.com/2.webp'></p>"
        ),
    }
    nodes = svc._build_content_item_nodes([item], is_folo=True)
    # Count all <img> across tree: must be 2 (in-place only), NOT 4 (no top duplicate dump)
    from app.services.telegraph_html import collect_img_srcs

    srcs = collect_img_srcs(nodes)
    assert srcs == [
        "https://static.ivonblog.com/1.webp",
        "https://static.ivonblog.com/2.webp",
    ]


# ---------------------------------------------------------------------------
# 2. Telegram CDN (cdn*.telesco.pe) image proxy rewriting & refresh
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_tg_cdn_image_proxy_rewrite_and_telegraph_prepare():
    from app.services.content_fetcher import is_tg_cdn_image_url, rewrite_tg_cdn_image_url
    from app.services.notification_service import NotificationService

    raw_tg = "https://cdn1.telesco.pe/file/ABC123.jpg"
    normal_url = "https://static.example.com/ok.webp"

    assert is_tg_cdn_image_url(raw_tg) is True
    assert is_tg_cdn_image_url(normal_url) is False

    rewritten = rewrite_tg_cdn_image_url(raw_tg, proxy_template="https://wsrv.nl/?url={url}&maxage=31d")
    assert rewritten.startswith("https://wsrv.nl/?url=https%3A%2F%2Fcdn1.telesco.pe%2Ffile%2FABC123.jpg")
    assert rewrite_tg_cdn_image_url(normal_url) == normal_url

    svc = NotificationService()
    fake_client = MagicMock()
    fake_client.head = AsyncMock()
    pages = [[
        {"tag": "img", "attrs": {"src": raw_tg}},
        {"tag": "figure", "children": [{"tag": "img", "attrs": {"src": normal_url}}]},
    ]]
    out = await svc._prepare_telegraph_images(fake_client, pages)
    assert out[0][0]["attrs"]["src"].startswith("https://wsrv.nl/?url=")
    assert out[0][1]["children"][0]["attrs"]["src"] == normal_url
    fake_client.head.assert_awaited_once()


# ---------------------------------------------------------------------------
# 3. Lingowhale full-text fetching & Telegraph rendering + strip_content_html
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_lingowhale_fulltext_enrichment_and_strip_html():
    from app.services.content_fetcher import enrich_lingowhale_items_fulltext
    from app.services.notification_service import strip_content_html

    items = [{
        "daily_id": "d1",
        "theme_groups": [{
            "theme": "AI",
            "entries": [
                {"entry_id": "e1", "entry_type": 7, "title": "短标题", "content": "短摘要", "url": "https://lingowhale.com/reader/web/e1"},
                {"entry_id": "e2", "entry_type": 53, "title": "聚合卡片", "content": "聚合摘要", "url": "https://lingowhale.com/reader/web/e2"},
            ],
        }],
    }]

    fake_detail = {
        "success": True,
        "data": {
            "entry_id": "e1",
            "title": "DeepSeek 完整长标题",
            "orig_url": "https://mp.weixin.qq.com/s/real-article",
            "author": "APPSO",
            "full_content": "第一段完整正文\n第二段完整正文",
            "content_html": "<p>第一段完整正文</p><p>第二段完整正文</p>",
            "viewpoints": ["支持百万上下文", "国产算力参与训练"],
            "image": "https://oss.example.com/cover.jpg",
        },
    }

    with patch("app.services.content_fetcher.fetch_lingowhale_entry_detail", new=AsyncMock(return_value=fake_detail)) as mock_fetch:
        count = await enrich_lingowhale_items_fulltext(items)

    # entry_type 53 skipped; entry_type 7 enriched
    assert count == 1
    mock_fetch.assert_awaited_once_with("e1")
    e1 = items[0]["theme_groups"][0]["entries"][0]
    assert e1["orig_url"] == "https://mp.weixin.qq.com/s/real-article"
    assert e1["full_content"].startswith("第一段完整正文")
    assert e1["content_html"].startswith("<p>第一段")
    assert e1["viewpoints"] == ["支持百万上下文", "国产算力参与训练"]

    # strip_content_html must clean nested theme_groups[*].entries[*].content_html
    cleaned = strip_content_html(items)
    assert "content_html" not in cleaned[0]["theme_groups"][0]["entries"][0]
    assert cleaned[0]["theme_groups"][0]["entries"][0]["orig_url"] == "https://mp.weixin.qq.com/s/real-article"


# ---------------------------------------------------------------------------
# 4. Passed (low-score) items rendering & Folo mark-passed-read
# ---------------------------------------------------------------------------


def test_passed_items_section_rendered_with_links_and_scores():
    from app.services.notification_service import NotificationService

    svc = NotificationService()
    passed = [
        {
            "title": "普通更新 A",
            "url": "https://example.com/a",
            "feed_title": "TechNews",
            "ai_score": 6.2,
            "ai_item_summary": "例行小版本修复",
            "ai_tags": ["科技"],
        },
        {
            "title": "普通讨论 B",
            "url": "https://example.com/b",
            "author": "Alice",
            "ai_score": 5.1,
            "ai_reason": "信息增量较少",
            "ai_tags": ["社区"],
        },
    ]
    nodes = svc._build_passed_items_nodes(passed)
    assert nodes[0]["tag"] == "h3"
    assert "2 条" in nodes[0]["children"][0]
    ul = [n for n in nodes if n["tag"] == "ul"][0]
    assert len(ul["children"]) == 2
    first_li = ul["children"][0]["children"]
    assert first_li[0] == {"tag": "b", "children": ["[6.2分] "]}
    assert first_li[1] == {"tag": "a", "attrs": {"href": "https://example.com/a"}, "children": ["普通更新 A"]}


@pytest.mark.asyncio
async def test_folo_marks_passed_items_read_and_records_for_undo():
    from app.services.notification_service import NotificationService

    svc = NotificationService()
    notification_data = {
        "subscription_id": "sub-folo-1",
        "type": "telegram",
        "ai_style": "normal",
        "config": {"folo_mark_passed_read": True},
        "data": {
            "source": "Folo 社媒",
            "total": 1,
            "raw_total": 3,
            "folo_view_category": "social",
            "items": [{"entry_id": "e-keep", "title": "高分条目", "url": "https://example.com/keep"}],
            "passed_items": [
                {"entry_id": "e-drop-1", "title": "低分条目1", "url": "https://example.com/d1", "ai_score": 5.5},
                {"entry_id": "e-drop-2", "title": "低分条目2", "url": "https://example.com/d2", "ai_score": 4.2},
            ],
            "all_folo_entries": [
                {"entry_id": "e-keep", "title": "高分条目"},
                {"entry_id": "e-drop-1", "title": "低分条目1"},
                {"entry_id": "e-drop-2", "title": "低分条目2"},
            ],
            "ai_summary": "精选总结",
        },
    }

    with (
        patch.object(svc, "_create_telegraph_page", new=AsyncMock(return_value="https://telegra.ph/test")),
        patch.object(svc, "_send_summary_text", new=AsyncMock(return_value={"success": True, "message_id": 777})),
        patch("app.services.notification_service.redis_client") as mock_redis,
        patch("app.services.notification_service.mark_folo_read", new=AsyncMock(return_value=True)) as mock_mark,
        patch("app.services.notification_service.settings") as mock_settings,
    ):
        mock_settings.TELEGRAM_BOT_TOKEN = "tok"
        mock_settings.TELEGRAM_CHAT_ID = "123"
        mock_redis.set_cache = AsyncMock()

        res = await svc._send_telegram_notification(notification_data)
        assert res["success"] is True

        # Wait a tick for ensure_future(mark_folo_read)
        import asyncio
        await asyncio.sleep(0)

        mock_mark.assert_awaited_once()
        marked_ids = mock_mark.call_args[0][0]
        assert marked_ids == ["e-keep", "e-drop-1", "e-drop-2"]

        # Push cache stores all 3 entries with [未入选] label for passed entries
        push_calls = [c for c in mock_redis.set_cache.call_args_list if str(c[0][0]).startswith("folo:push:")]
        assert len(push_calls) == 1
        cached_payload = push_calls[0][0][1]
        assert cached_payload["entry_ids"] == ["e-keep", "e-drop-1", "e-drop-2"]
        assert cached_payload["titles"][1].startswith("[未入选]")


# ---------------------------------------------------------------------------
# 5. /config displays full custom rubric + presets + cfgp opens new message
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_config_panel_shows_full_rubric_and_cfgp_opens_new_message():
    from app.services.telegram_polling import TelegramPolling

    poller = TelegramPolling()
    poller._answer_callback = AsyncMock()
    poller._send_with_keyboard = AsyncMock()
    poller._edit_with_keyboard = AsyncMock()

    long_rubric = "重点关注开源大模型发布、推理框架性能优化与工程实践，营销软文和标题党全部打 3 分以下，有明确数据或源码的优先 7 分以上。"
    sub_obj = {
        "id": "sub-cfg-1",
        "name": "Folo 通知",
        "type": "folo",
        "ai_style": "normal",
        "notification_method": "telegram",
        "config": {
            "folo_view": "notifications",
            "score_threshold": 6.0,
            "scoring_rubric": long_rubric,
        },
    }
    poller._call_api = AsyncMock(return_value=sub_obj)

    text, markup = poller._render_config_panel(sub_obj)
    # Full rubric shown in blockquote (NOT truncated at 40 chars!)
    assert long_rubric in text
    assert "<blockquote>" in text
    flat_cbs = [btn["callback_data"] for row in markup["inline_keyboard"] for btn in row]
    assert "cfgf:sub-cfg-1:rb" in flat_cbs
    assert "cfgt:sub-cfg-1:fmp" in flat_cbs

    # Clicking cfgp from a pushed digest sends a NEW message (does not edit/overwrite push)
    await poller._handle_cfg_open_new("cq-1", 999, "sub-cfg-1")
    poller._send_with_keyboard.assert_awaited_once()
    poller._edit_with_keyboard.assert_not_awaited()

    # Clicking cfgf:sub-cfg-1:rb shows current full rubric + one-tap templates
    await poller._handle_cfg_select_field("cq-2", 999, 88, "sub-cfg-1", "rb")
    poller._edit_with_keyboard.assert_awaited_once()
    _, _, rb_text, rb_markup = poller._edit_with_keyboard.call_args[0]
    assert long_rubric in rb_text
    rb_cbs = [btn["callback_data"] for row in rb_markup["inline_keyboard"] for btn in row]
    assert "cfgv:sub-cfg-1:rb:relaxed" in rb_cbs
    assert "cfgv:sub-cfg-1:rb:tech" in rb_cbs
    assert "cfgv:sub-cfg-1:rb:off" in rb_cbs


# ---------------------------------------------------------------------------
# 6. Proxy-aware SSRF validation (avoids Teredo 2001:: / Fake-IP false blocks)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_validate_public_http_url_via_proxy_allows_public_domain_blocks_private_literals():
    from app.core.url_security import UnsafeURLError, validate_public_http_url

    # Under via_proxy=True, public domain skips poisoned local DNS (e.g. 2001::68f4:2e55)
    with patch("app.core.url_security._resolve_hostname", new=AsyncMock(return_value={"2001::68f4:2e55"})):
        ok_url = await validate_public_http_url(
            "http://open.live.bbc.co.uk/mediaselector/6/redir/test.mp3",
            via_proxy=True,
        )
        assert ok_url.startswith("http://open.live.bbc.co.uk/")

        # Without proxy, poisoned Teredo address is still rejected
        with pytest.raises(UnsafeURLError):
            await validate_public_http_url(
                "http://open.live.bbc.co.uk/mediaselector/6/redir/test.mp3",
                via_proxy=False,
            )

    # Even with via_proxy=True, private IP literals & private domains remain strictly blocked
    for bad in (
        "http://127.0.0.1:8000/secret",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1/admin",
        "http://localhost/test",
        "http://service.internal/api",
    ):
        with pytest.raises(UnsafeURLError):
            await validate_public_http_url(bad, via_proxy=True)


# ---------------------------------------------------------------------------
# 7. Audio full transcription + translation Telegraph auto-pagination (>64KB)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_audio_full_page_auto_paginates_when_exceeding_telegraph_limit():
    import json
    from app.services.notification_service import NotificationService, TELEGRAPH_CONTENT_LIMIT

    svc = NotificationService()
    # 25KB English transcript (single giant line like Whisper output) + 30KB Chinese translation (>64KB UTF-8)
    long_en = "This is a long podcast sentence about global politics. " * 500
    long_zh = "这是一段关于国际政治的完整中文翻译段落，用于验证超长播客分页功能。" * 400

    mock_client = MagicMock()
    paged_mock = AsyncMock(return_value="https://telegra.ph/audio-full-page-1")
    with patch.object(svc, "_create_paged_telegraph", new=paged_mock):
        url = await svc._create_audio_full_page(
            mock_client, "tok", "Americast Episode", "folo播客", long_en, long_zh
        )

    assert url == "https://telegra.ph/audio-full-page-1"
    paged_mock.assert_awaited_once()
    pages = paged_mock.call_args[0][2]
    assert len(pages) >= 2
    for p in pages:
        assert len(json.dumps(p, ensure_ascii=False).encode("utf-8")) <= TELEGRAPH_CONTENT_LIMIT


def test_settings_loads_env_example_and_empty_list_fields(tmp_path):
    """回归：cp .env.example .env 与空列表字段不应导致 pydantic-settings 启动崩溃。"""
    from pathlib import Path
    from app.core.config import Settings

    env_example = Path(__file__).resolve().parent.parent / ".env.example"
    s = Settings(_env_file=str(env_example))
    assert s.EMAIL_TO == []
    assert s.API_KEYS == ["your_api_key_here"]

    empty_env = tmp_path / ".env"
    empty_env.write_text(
        "EMAIL_TO=\nTELEGRAM_ALLOWED_CHAT_IDS=\nALLOWED_PRIVATE_HOSTS=a.local,b.local\nAPI_KEYS=\n",
        encoding="utf-8",
    )
    s2 = Settings(_env_file=str(empty_env))
    assert s2.EMAIL_TO == []
    assert s2.TELEGRAM_ALLOWED_CHAT_IDS == []
    assert s2.ALLOWED_PRIVATE_HOSTS == ["a.local", "b.local"]
    assert s2.API_KEYS == []

