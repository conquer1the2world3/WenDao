import pytest
from unittest.mock import AsyncMock, patch, MagicMock
import json

from app.services.content_fetcher import ContentFetcher


class TestFoloTimelineReadFalse:
    """Test read:false parameter for all Folo views"""

    @pytest.mark.asyncio
    async def test_audio_view_sends_read_false(self):
        """Audio view (view=4) should send read:false to API"""
        fetcher = ContentFetcher()
        
        # Mock the API response
        mock_response = AsyncMock()
        mock_response.status = 200
        mock_response.json = AsyncMock(return_value={
            "code": 0,
            "data": [
                {"read": False, "entries": {"title": "Test Audio", "url": "http://test.com"}, "feeds": {"title": "Test Feed"}}
            ]
        })
        mock_response.__aenter__ = AsyncMock(return_value=mock_response)
        mock_response.__aexit__ = AsyncMock(return_value=False)
        
        mock_session = AsyncMock()
        mock_session.post = MagicMock(return_value=mock_response)
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock(return_value=False)
        
        with patch("app.services.content_fetcher._create_session", return_value=mock_session):
            result = await fetcher._fetch_folo_timeline_single(
                url="https://api.folo.is/entries",
                headers={},
                folo_view=4,  # audio view
                limit=5,
                unread_only=None,
                cursor=None
            )
        
        # Verify the API was called with read:false
        call_args = mock_session.post.call_args
        payload = call_args[1].get("json") or call_args[0][1] if len(call_args[0]) > 1 else call_args[1].get("json")
        assert payload.get("read") is False, "Audio view should send read:false"

    @pytest.mark.asyncio
    async def test_non_audio_view_sends_read_false(self):
        """Non-audio views should also send read:false to API"""
        fetcher = ContentFetcher()
        
        mock_response = AsyncMock()
        mock_response.status = 200
        mock_response.json = AsyncMock(return_value={
            "code": 0,
            "data": [
                {"read": False, "entries": {"title": "Test Article", "url": "http://test.com"}, "feeds": {"title": "Test Feed"}}
            ]
        })
        mock_response.__aenter__ = AsyncMock(return_value=mock_response)
        mock_response.__aexit__ = AsyncMock(return_value=False)
        
        mock_session = AsyncMock()
        mock_session.post = MagicMock(return_value=mock_response)
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock(return_value=False)
        
        with patch("app.services.content_fetcher._create_session", return_value=mock_session):
            result = await fetcher._fetch_folo_timeline_single(
                url="https://api.folo.is/entries",
                headers={},
                folo_view=0,  # articles view
                limit=5,
                unread_only=None,
                cursor=None
            )
        
        # Verify the API was called WITH read:false
        call_args = mock_session.post.call_args
        payload = call_args[1].get("json") or call_args[0][1] if len(call_args[0]) > 1 else call_args[1].get("json")
        assert payload.get("read") is False, "Non-audio view should also send read:false"

    @pytest.mark.asyncio
    async def test_client_side_filtering_still_works(self):
        """Client-side filtering should still remove read entries"""
        fetcher = ContentFetcher()
        
        mock_response = AsyncMock()
        mock_response.status = 200
        mock_response.json = AsyncMock(return_value={
            "code": 0,
            "data": [
                {"read": True, "entries": {"title": "Read Entry", "url": "http://test.com"}, "feeds": {"title": "Test Feed"}},
                {"read": False, "entries": {"title": "Unread Entry", "url": "http://test2.com"}, "feeds": {"title": "Test Feed"}}
            ]
        })
        mock_response.__aenter__ = AsyncMock(return_value=mock_response)
        mock_response.__aexit__ = AsyncMock(return_value=False)
        
        mock_session = AsyncMock()
        mock_session.post = MagicMock(return_value=mock_response)
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock(return_value=False)
        
        with patch("app.services.content_fetcher._create_session", return_value=mock_session):
            result = await fetcher._fetch_folo_timeline_single(
                url="https://api.folo.is/entries",
                headers={},
                folo_view=4,
                limit=5,
                unread_only=None,
                cursor=None
            )
        
        # Should only return the unread entry
        assert result.get("success") is not False
        items = result.get("items", [])
        assert len(items) == 1, "Should only return unread entries"
        assert items[0].get("title") == "Unread Entry"


_FOLO_WITH_ALBUM = [
    {"type": "photo", "url": "https://cdn1.telesco.pe/file/A.jpg"},
    {"type": "photo", "url": "https://cdn1.telesco.pe/file/B.jpg"},
    {"type": "video", "url": "https://cdn1.telesco.pe/file/C.mp4", "preview_image_url": "https://cdn1.telesco.pe/file/C.jpg"},
]

_TG_PAGE_HTML = """
<div class="tgme_widget_message js-widget_message" data-post="chan/100">
  <a class="tgme_widget_message_photo_wrap" style="background-image:url('https://cdn1.telesco.pe/file/NEIGHBOR.jpg')"></a>
</div>
<div class="tgme_widget_message js-widget_message" data-post="chan/101">
  <a class="tgme_widget_message_photo_wrap" style="background-image:url('https://cdn1.telesco.pe/file/ONE.jpg')"></a>
  <a class="tgme_widget_message_photo_wrap" style="background-image:url('https://cdn1.telesco.pe/file/TWO.jpg')"></a>
</div>
<div class="tgme_widget_message js-widget_message" data-post="chan/102">
  <div class="tgme_widget_message_text">no image here</div>
</div>
"""


class _FakeResponse:
    def __init__(self, status=200, text=""):
        self.status = status
        self._text = text

    async def text(self):
        return self._text


class _FakeSession:
    def __init__(self, head_status=404, page_html=_TG_PAGE_HTML):
        self.head_status = head_status
        self.page_html = page_html
        self.headed = []

    async def head(self, url, **kwargs):
        self.headed.append(url)
        return _FakeResponse(self.head_status)

    async def get(self, url, **kwargs):
        return _FakeResponse(200, self.page_html)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


class TestFoloImages:
    def test_pick_folo_images_keeps_album_photos(self):
        from app.services.content_fetcher import pick_folo_images

        assert pick_folo_images(_FOLO_WITH_ALBUM) == [
            "https://cdn1.telesco.pe/file/A.jpg",
            "https://cdn1.telesco.pe/file/B.jpg",
            "https://cdn1.telesco.pe/file/C.jpg",
        ]

    def test_extract_telegram_post_images_album(self):
        from app.services.content_fetcher import extract_telegram_post_images

        assert extract_telegram_post_images(_TG_PAGE_HTML, "chan", "101") == [
            "https://cdn1.telesco.pe/file/ONE.jpg",
            "https://cdn1.telesco.pe/file/TWO.jpg",
        ]

    def test_extract_telegram_post_images_ignores_neighbor(self):
        from app.services.content_fetcher import extract_telegram_post_images

        images = extract_telegram_post_images(_TG_PAGE_HTML, "chan", "101")
        assert "https://cdn1.telesco.pe/file/NEIGHBOR.jpg" not in images

    def test_extract_telegram_post_images_without_photo(self):
        from app.services.content_fetcher import extract_telegram_post_images

        assert extract_telegram_post_images(_TG_PAGE_HTML, "chan", "102") == []

    @pytest.mark.asyncio
    async def test_refresh_uses_target_post_images(self):
        fetcher = ContentFetcher()
        item = {
            "url": "https://t.me/chan/101",
            "image": "https://cdn1.telesco.pe/file/STALE.jpg",
            "images": ["https://cdn1.telesco.pe/file/STALE.jpg"],
        }
        session = _FakeSession(head_status=404)

        with patch("app.services.content_fetcher._create_session", return_value=session):
            fixed = await fetcher._refresh_telegram_images([item])

        assert fixed == 1
        assert item["images"] == [
            "https://cdn1.telesco.pe/file/ONE.jpg",
            "https://cdn1.telesco.pe/file/TWO.jpg",
        ]
        assert item["image"] == "https://cdn1.telesco.pe/file/ONE.jpg"

    @pytest.mark.asyncio
    async def test_refresh_clears_when_post_has_no_photo(self):
        fetcher = ContentFetcher()
        item = {
            "url": "https://t.me/chan/102",
            "image": "https://cdn1.telesco.pe/file/STALE.jpg",
            "images": ["https://cdn1.telesco.pe/file/STALE.jpg"],
        }
        session = _FakeSession(head_status=404)

        with patch("app.services.content_fetcher._create_session", return_value=session):
            await fetcher._refresh_telegram_images([item])

        assert item["images"] == []
        assert item["image"] == ""

    @pytest.mark.asyncio
    async def test_refresh_keeps_valid_images(self):
        fetcher = ContentFetcher()
        item = {
            "url": "https://t.me/chan/101",
            "image": "https://cdn1.telesco.pe/file/OK.jpg",
            "images": ["https://cdn1.telesco.pe/file/OK.jpg"],
        }
        session = _FakeSession(head_status=200)

        with patch("app.services.content_fetcher._create_session", return_value=session):
            fixed = await fetcher._refresh_telegram_images([item])

        assert fixed == 0
        assert item["images"] == ["https://cdn1.telesco.pe/file/OK.jpg"]
        assert not item.get("image_refreshed")


class TestTelegraphHtml:
    def test_block_images_keep_document_order(self):
        from app.services.telegraph_html import html_to_telegraph_nodes

        nodes = html_to_telegraph_nodes(
            '<p>before</p><img src="https://x/a.jpg"><p>after</p>'
        )

        assert [n["tag"] for n in nodes] == ["p", "img", "p"]

    def test_img_inside_paragraph_stays_between_text(self):
        from app.services.telegraph_html import html_to_telegraph_nodes

        nodes = html_to_telegraph_nodes('<p>left <img src="https://x/a.jpg"> right</p>')

        # Split out of <p> into standalone <figure> so Telegraph won't hoist <img> to bottom
        assert [n["tag"] for n in nodes] == ["p", "figure", "p"]
        assert nodes[0]["children"] == ["left"]
        assert nodes[1]["children"][0]["tag"] == "img"
        assert nodes[1]["children"][0]["attrs"]["src"] == "https://x/a.jpg"
        assert nodes[2]["children"] == ["right"]

    def test_figure_and_figcaption_preserved(self):
        from app.services.telegraph_html import html_to_telegraph_nodes

        nodes = html_to_telegraph_nodes(
            '<figure><img src="https://x/a.jpg"><figcaption>caption</figcaption></figure>'
        )

        assert nodes[0]["tag"] == "figure"
        assert nodes[0]["children"][0]["tag"] == "img"
        assert nodes[0]["children"][1] == {"tag": "figcaption", "children": ["caption"]}

    def test_headings_map_to_telegraph_levels(self):
        from app.services.telegraph_html import html_to_telegraph_nodes

        nodes = html_to_telegraph_nodes("<h1>A</h1><h2>B</h2><h3>C</h3><h5>D</h5>")

        assert [n["tag"] for n in nodes] == ["h3", "h3", "h4", "h4"]

    def test_inline_markup_and_links(self):
        from app.services.telegraph_html import html_to_telegraph_nodes

        nodes = html_to_telegraph_nodes(
            '<p><strong>bold</strong> <a href="https://x/y">link</a> <code>c</code></p>'
        )

        children = nodes[0]["children"]
        assert children[0] == {"tag": "b", "children": ["bold"]}
        assert children[2] == {"tag": "a", "attrs": {"href": "https://x/y"}, "children": ["link"]}
        assert children[4] == {"tag": "code", "children": ["c"]}

    def test_script_and_style_are_dropped(self):
        from app.services.telegraph_html import html_to_telegraph_nodes

        nodes = html_to_telegraph_nodes(
            '<script>bad()</script><style>.x{}</style><p>ok</p>'
        )

        assert [n["tag"] for n in nodes] == ["p"]
        assert nodes[0]["children"] == ["ok"]

    def test_lists_and_pre(self):
        from app.services.telegraph_html import html_to_telegraph_nodes

        nodes = html_to_telegraph_nodes(
            "<ul><li>one</li><li>two</li></ul><pre>code line</pre>"
        )

        assert [n["tag"] for n in nodes] == ["ul", "pre"]
        assert nodes[0]["children"] == [
            {"tag": "li", "children": ["one"]},
            {"tag": "li", "children": ["two"]},
        ]
        assert nodes[1]["children"] == ["code line"]

    def test_text_limit_truncates_text(self):
        from app.services.telegraph_html import html_to_telegraph_nodes

        nodes = html_to_telegraph_nodes("<p>" + "a" * 100 + "</p>", text_limit=10)

        assert "".join(nodes[0]["children"]) == "a" * 10

    def test_relative_image_src_is_skipped(self):
        from app.services.telegraph_html import html_to_telegraph_nodes

        nodes = html_to_telegraph_nodes('<p>x</p><img src="/local.jpg">')

        assert [n["tag"] for n in nodes] == ["p"]


class TestArticleContentNodes:
    def test_article_renders_html_in_original_order(self):
        from app.services.notification_service import NotificationService

        svc = NotificationService()
        item = {
            "title": "T",
            "url": "https://example.com/a",
            "summary": "plain summary",
            "images": ["https://x/cover.jpg"],
            "content_html": '<p>para1</p><img src="https://x/inline.jpg"><p>para2</p>',
        }

        nodes = svc._build_content_item_nodes([item], True)

        assert [n["tag"] for n in nodes] == ["h3", "p", "img", "p", "p", "hr"]
        assert nodes[1]["children"] == ["para1"]
        assert nodes[2]["attrs"]["src"] == "https://x/inline.jpg"
        assert nodes[3]["children"] == ["para2"]
        assert not any(
            n.get("attrs", {}).get("src") == "https://x/cover.jpg" for n in nodes
        )

    def test_article_without_html_images_prepends_media_images(self):
        from app.services.notification_service import NotificationService

        svc = NotificationService()
        item = {
            "title": "T",
            "summary": "plain summary",
            "images": ["https://x/cover.jpg"],
            "content_html": "<p>only text</p>",
        }

        nodes = svc._build_content_item_nodes([item], True)

        assert [n["tag"] for n in nodes] == ["h3", "img", "p", "hr"]
        assert nodes[1]["attrs"]["src"] == "https://x/cover.jpg"

    @pytest.mark.asyncio
    async def test_save_history_strips_content_html(self):
        from app.services.notification_service import NotificationService

        svc = NotificationService()
        saved = {}

        async def fake_save(record):
            saved.update(record)

        async def fake_index(record):
            return None

        with patch(
            "app.services.notification_service.redis_client.save_history",
            side_effect=fake_save,
        ), patch(
            "app.services.notification_service.rag_service.add_to_index",
            side_effect=fake_index,
        ):
            await svc._save_history(
                {
                    "subscription_id": "s1",
                    "data": {
                        "source": "folo",
                        "items": [{"title": "t", "content_html": "<p>x</p>"}],
                    },
                },
                {},
            )

        assert saved["items"] == [{"title": "t"}]

