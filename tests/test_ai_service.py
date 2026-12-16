import pytest
from unittest.mock import AsyncMock, patch, MagicMock
from app.services.ai_service import AIService, STYLE_PRESETS, LINGOWHALE_STYLE_PRESETS, AUDIO_TRANSLATION_PROMPT


class TestModelSelection:
    def test_model_comes_from_settings_not_hardcoded(self):
        """模型名必须来自 settings，不允许在代码里写死。"""
        from app.core.config import settings
        assert settings.OPENAI_MODEL
        assert ":" in settings.OPENAI_MODEL or settings.OPENAI_MODEL  # 非空即可

    def test_embedding_model_comes_from_settings(self):
        from app.core.config import settings
        assert settings.EMBEDDING_MODEL
        assert settings.EMBEDDING_DIM > 0

    def test_no_hardcoded_model_names_in_ai_service(self):
        """ai_service.py 中不应再出现 qwen3:8b / qwen3:4b 等硬编码模型名。"""
        with open("app/services/ai_service.py") as f:
            content = f.read()
        assert '"qwen3:8b"' not in content
        assert '"qwen3:4b"' not in content

    def test_no_hardcoded_embedding_model_in_rag_service(self):
        with open("app/services/rag_service.py") as f:
            content = f.read()
        assert '"qwen3-embedding:8b"' not in content


class TestSamplingParams:
    def test_all_style_presets_have_sampling_params(self):
        for name, preset in STYLE_PRESETS.items():
            assert "top_p" in preset, f"{name} missing top_p"
            assert "frequency_penalty" in preset, f"{name} missing frequency_penalty"
            assert "presence_penalty" in preset, f"{name} missing presence_penalty"

    def test_all_lingowhale_presets_have_sampling_params(self):
        for name, preset in LINGOWHALE_STYLE_PRESETS.items():
            assert "top_p" in preset, f"{name} missing top_p"
            assert "frequency_penalty" in preset, f"{name} missing frequency_penalty"
            assert "presence_penalty" in preset, f"{name} missing presence_penalty"

    def test_audio_translation_prompt_has_sampling_params(self):
        assert "top_p" in AUDIO_TRANSLATION_PROMPT
        assert "frequency_penalty" in AUDIO_TRANSLATION_PROMPT
        assert "presence_penalty" in AUDIO_TRANSLATION_PROMPT

    def test_concise_has_low_top_p(self):
        assert STYLE_PRESETS["concise"]["top_p"] == 0.85

    def test_humorous_has_high_top_p(self):
        assert STYLE_PRESETS["humorous"]["top_p"] == 1.0

    def test_humorous_has_nonzero_frequency_penalty(self):
        assert STYLE_PRESETS["humorous"]["frequency_penalty"] == 0.2

    def test_no_duplicate_keys_in_presets(self):
        import re
        with open("app/services/ai_service.py") as f:
            content = f.read()
        lines = content.split("\n")
        for i, line in enumerate(lines):
            if '"top_p"' in line:
                for j in range(i + 1, min(i + 6, len(lines))):
                    assert '"top_p"' not in lines[j], f"Duplicate top_p at lines {i+1} and {j+1}"


class TestCallOpenAIApiSignature:
    def test_has_all_new_params(self):
        import inspect
        sig = inspect.signature(AIService.call_openai_api)
        params = list(sig.parameters.keys())
        assert "model" in params
        assert "top_p" in params
        assert "frequency_penalty" in params
        assert "presence_penalty" in params

    def test_has_all_backward_compat_params(self):
        import inspect
        sig = inspect.signature(AIService.call_openai_api)
        params = list(sig.parameters.keys())
        assert "prompt" in params
        assert "max_tokens" in params
        assert "temperature" in params
