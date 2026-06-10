import asyncio
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from app.services.audio_transcription import AudioTranscriptionService, AudioTranscriptionError
from app.services.ai_service import AIService, AUDIO_TRANSLATION_PROMPT


class TestAudioTranscriptionService:
    def setup_method(self):
        AudioTranscriptionService._model = None

    def test_service_instantiates(self):
        svc = AudioTranscriptionService()
        assert svc is not None
        assert hasattr(svc, "download_audio")
        assert hasattr(svc, "transcribe")
        assert hasattr(svc, "transcribe_from_url")

    @pytest.mark.asyncio
    async def test_download_audio_too_large_via_content_length(self):
        svc = AudioTranscriptionService()

        class FakeContent:
            async def iter_chunked(self, size):
                yield b"x" * 100

        class FakeResp:
            status = 200
            headers = {"Content-Length": str(51 * 1024 * 1024)}
            content = FakeContent()

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                pass

        class FakeSession:
            def get(self, *a, **kw):
                return FakeResp()

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                pass

        with patch("aiohttp.ClientSession", return_value=FakeSession()):
            with patch("aiohttp.TCPConnector", return_value=MagicMock()):
                with pytest.raises(ValueError, match="too large"):
                    await svc.download_audio("http://test/audio.mp3")

    @pytest.mark.asyncio
    async def test_download_audio_too_large_via_streaming(self):
        svc = AudioTranscriptionService()

        class FakeContent:
            async def iter_chunked(self, size):
                yield b"x" * (51 * 1024 * 1024)

        class FakeResp:
            status = 200
            headers = {}
            content = FakeContent()

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                pass

        class FakeSession:
            def get(self, *a, **kw):
                return FakeResp()

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                pass

        with patch("aiohttp.ClientSession", return_value=FakeSession()):
            with patch("aiohttp.TCPConnector", return_value=MagicMock()):
                with pytest.raises(ValueError, match="too large"):
                    await svc.download_audio("http://test/audio.mp3")

    @pytest.mark.asyncio
    async def test_transcribe_with_mock_model(self):
        svc = AudioTranscriptionService()
        mock_seg = MagicMock()
        mock_seg.text = " Hello world"
        mock_info = MagicMock()
        mock_info.language = "en"

        async def fake_transcribe(path):
            return "Hello world"

        svc._transcribe_sync = MagicMock(return_value="Hello world")
        result = await svc.transcribe("/tmp/test.mp3")
        assert result == "Hello world"
        svc._transcribe_sync.assert_called_once_with("/tmp/test.mp3")

    @pytest.mark.asyncio
    async def test_transcribe_raises_on_model_error(self):
        svc = AudioTranscriptionService()
        svc._transcribe_sync = MagicMock(side_effect=RuntimeError("CUDA error"))

        with pytest.raises(AudioTranscriptionError, match="Transcription failed"):
            await svc.transcribe("/tmp/test.mp3")

    @pytest.mark.asyncio
    async def test_transcribe_from_url_cleans_up_temp_file(self):
        svc = AudioTranscriptionService()
        svc._transcribe_sync = MagicMock(return_value="Test")

        with patch.object(svc, "download_audio", new=AsyncMock(return_value="/tmp/fake_audio.mp3")):
            with patch("os.unlink") as mock_unlink:
                result = await svc.transcribe_from_url("http://test/audio.mp3")
                assert result == "Test"
                mock_unlink.assert_called_once_with("/tmp/fake_audio.mp3")


class TestAudioTranslationPrompt:
    def test_prompt_has_transcription_placeholder(self):
        assert "{transcription}" in AUDIO_TRANSLATION_PROMPT["prompt"]

    def test_prompt_has_required_keys(self):
        assert "prompt" in AUDIO_TRANSLATION_PROMPT
        assert "temperature" in AUDIO_TRANSLATION_PROMPT
        assert "max_tokens" in AUDIO_TRANSLATION_PROMPT

    def test_prompt_mentions_summary_and_vocabulary(self):
        prompt = AUDIO_TRANSLATION_PROMPT["prompt"]
        assert "摘要" in prompt
        assert "词汇" in prompt

    @pytest.mark.asyncio
    async def test_generate_notification_uses_audio_prompt_when_transcription_present(self):
        svc = AIService()
        captured_prompt = {}

        async def mock_call(prompt, max_tokens, temp):
            captured_prompt["prompt"] = prompt
            return {"success": True, "content": "摘要：测试内容\n词汇：test — 测试"}

        svc.call_openai_api = mock_call

        context = {
            "data": {
                "items": [{"title": "Test", "audio_url": "http://test.mp3"}],
                "folo_view_category": "audio",
            },
            "subscription_name": "Test Audio",
            "ai_style": "normal",
            "type": "folo",
            "transcription": "This is a test podcast about technology.",
        }
        result = await svc.generate_notification_content(context)
        assert result.get("success")
        assert "This is a test podcast" in captured_prompt.get("prompt", "")

    @pytest.mark.asyncio
    async def test_generate_notification_falls_back_without_transcription(self):
        svc = AIService()
        captured_prompt = {}

        async def mock_call(prompt, max_tokens, temp):
            captured_prompt["prompt"] = prompt
            return {"success": True, "content": "推荐：这是一期好播客"}

        svc.call_openai_api = mock_call

        context = {
            "data": {
                "items": [{"title": "Test", "audio_url": ""}],
                "folo_view_category": "audio",
            },
            "subscription_name": "Test Audio",
            "ai_style": "normal",
            "type": "folo",
        }
        result = await svc.generate_notification_content(context)
        assert result.get("success")
        assert "转录文本" not in captured_prompt.get("prompt", "")


class TestAudioTelegraphNodes:
    @pytest.mark.asyncio
    async def test_audio_telegraph_page_structure(self):
        from app.services.notification_service import NotificationService
        svc = NotificationService()

        items = [
            {
                "title": "Americast: World Cup",
                "url": "https://bbc.co.uk/programmes/p0nq8yyv",
                "audio_url": "https://bbc.co.uk/audio.mp3",
                "author": "BBC",
                "feed_title": "Americast",
                "published_at": "2024-06-05",
                "transcription": "This is about the World Cup.",
            }
        ]
        ai_summary = "📋 中文摘要：这期节目讨论了世界杯。\n\n📝 重点词汇表：\nWorld Cup — 世界杯"

        with patch("httpx.AsyncClient") as mock_client_cls:
            mock_client = AsyncMock()
            mock_client_cls.return_value.__aenter__ = AsyncMock(return_value=mock_client)
            mock_client_cls.return_value.__aexit__ = AsyncMock(return_value=None)
            mock_client.post = AsyncMock(side_effect=[
                MagicMock(json=lambda: {"ok": True, "result": {"access_token": "test_token"}}),
                MagicMock(json=lambda: {"ok": True, "result": {"url": "https://telegra.ph/test-page"}}),
            ])

            result = await svc._create_telegraph_page(items, "BBC Podcast", ai_summary, is_folo=True, is_audio=True)

        assert result == "https://telegra.ph/test-page"
        call_args = mock_client.post.call_args_list[1]
        content_json = call_args[1]["json"]["content"]
        import json
        nodes = json.loads(content_json)
        node_texts = str(nodes)
        assert "中文摘要" in node_texts
        assert "重点词汇" in node_texts
        assert "节目信息" in node_texts
        assert "音频摘要" in call_args[1]["json"]["title"]
