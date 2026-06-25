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
