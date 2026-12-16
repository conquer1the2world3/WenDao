import asyncio
import gc
import logging
import os
import tempfile

import httpx

from app.core.config import settings
from app.core.url_security import (
    DEFAULT_MAX_REDIRECTS,
    UnsafeURLError,
    get_allowed_private_hosts,
    is_redirect_status,
    redact_url,
    resolve_redirect_url,
    validate_public_http_url,
)

logger = logging.getLogger(__name__)


class AudioTranscriptionError(Exception):
    pass


class AudioTranscriptionService:
    _model = None

    async def download_audio(self, url: str) -> str:
        MAX_SIZE = 50 * 1024 * 1024
        UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        allowed_hosts = get_allowed_private_hosts(settings)
        use_proxy = bool(settings.PROXY_URL)
        try:
            current_url = await validate_public_http_url(
                url, allow_private_hosts=allowed_hosts, via_proxy=use_proxy
            )
        except UnsafeURLError as e:
            raise AudioTranscriptionError(
                f"Blocked unsafe audio URL ({redact_url(url)}): {e}"
            ) from e

        proxies = {"http://": settings.PROXY_URL, "https://": settings.PROXY_URL} if settings.PROXY_URL else None
        try:
            async with httpx.AsyncClient(proxies=proxies, timeout=httpx.Timeout(120.0)) as client:
                resp = None
                for hop in range(DEFAULT_MAX_REDIRECTS + 1):
                    await validate_public_http_url(
                        current_url, allow_private_hosts=allowed_hosts, via_proxy=use_proxy
                    )
                    resp = await client.get(
                        current_url, headers={"User-Agent": UA}, follow_redirects=False
                    )
                    location = resp.headers.get("location") or resp.headers.get("Location")
                    if is_redirect_status(resp.status_code) and location:
                        if hop == DEFAULT_MAX_REDIRECTS:
                            raise AudioTranscriptionError(
                                f"Too many redirects downloading audio: {redact_url(url)}"
                            )
                        current_url = resolve_redirect_url(current_url, location)
                        continue
                    break
                if resp is None or resp.status_code != 200:
                    code = resp.status_code if resp is not None else "unknown"
                    raise AudioTranscriptionError(
                        f"HTTP {code} downloading audio: {redact_url(current_url)}"
                    )
                content_length = resp.headers.get("Content-Length")
                if content_length and int(content_length) > MAX_SIZE:
                    raise ValueError(
                        f"Audio too large: {int(content_length)} bytes > {MAX_SIZE}"
                    )
                suffix = ".mp3"
                for ext in (".m4a", ".aac", ".ogg", ".wav"):
                    if ext in current_url.lower():
                        suffix = ext
                        break
                tmp = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
                total = 0
                try:
                    async for chunk in resp.aiter_bytes(65536):
                        total += len(chunk)
                        if total > MAX_SIZE:
                            tmp.close()
                            os.unlink(tmp.name)
                            raise ValueError(
                                f"Audio too large: exceeded {MAX_SIZE} bytes"
                            )
                        tmp.write(chunk)
                    tmp.close()
                    logger.info(f"Downloaded audio: {total} bytes → {tmp.name}")
                    return tmp.name
                except Exception:
                    try:
                        tmp.close()
                        os.unlink(tmp.name)
                    except Exception:
                        pass
                    raise
        except UnsafeURLError as e:
            raise AudioTranscriptionError(
                f"Blocked unsafe audio redirect ({redact_url(url)}): {e}"
            ) from e
        except (ValueError, AudioTranscriptionError):
            raise
        except Exception as e:
            raise AudioTranscriptionError(f"Failed to download audio: {e}") from e

    async def transcribe(self, audio_path: str) -> str:
        loop = asyncio.get_event_loop()
        try:
            return await loop.run_in_executor(None, self._transcribe_sync, audio_path)
        except Exception as e:
            raise AudioTranscriptionError(f"Transcription failed: {e}") from e

    def _transcribe_sync(self, audio_path: str) -> str:
        from faster_whisper import WhisperModel
        try:
            if AudioTranscriptionService._model is None:
                logger.info(
                    f"Loading faster-whisper model: {settings.WHISPER_MODEL_SIZE} "
                    f"on {settings.WHISPER_DEVICE}"
                )
                # int8_float16 在 CUDA 上显著降低宿主内存与显存峰值，防止 4GB WSL OOM (SIGKILL)
                compute_type = "int8_float16" if settings.WHISPER_DEVICE == "cuda" else "int8"
                AudioTranscriptionService._model = WhisperModel(
                    settings.WHISPER_MODEL_SIZE,
                    device=settings.WHISPER_DEVICE,
                    compute_type=compute_type,
                )
                logger.info("faster-whisper model loaded")
            model = AudioTranscriptionService._model
            segments, info = model.transcribe(
                audio_path, language="en", beam_size=1, vad_filter=True
            )
            full_text = " ".join(seg.text for seg in segments).strip()
            logger.info(
                f"Transcription complete: {len(full_text)} chars, "
                f"language={info.language}"
            )
            return full_text
        finally:
            # 转写完毕释放模型，避免常驻占用 2-3GB 宿主 RAM 触发 WSL OOM Kill
            AudioTranscriptionService._model = None
            gc.collect()

    async def transcribe_from_url(self, url: str) -> str:
        audio_path = await self.download_audio(url)
        try:
            return await self.transcribe(audio_path)
        finally:
            try:
                os.unlink(audio_path)
                logger.debug(f"Cleaned up temp audio: {audio_path}")
            except Exception as e:
                logger.warning(f"Failed to clean up {audio_path}: {e}")
