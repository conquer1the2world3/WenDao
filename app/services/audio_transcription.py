import asyncio
import logging
import os
import tempfile

import httpx

from app.core.config import settings

logger = logging.getLogger(__name__)


class AudioTranscriptionError(Exception):
    pass


class AudioTranscriptionService:
    _model = None

    async def download_audio(self, url: str) -> str:
        MAX_SIZE = 50 * 1024 * 1024
        UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        proxies = {"http://": settings.PROXY_URL, "https://": settings.PROXY_URL} if settings.PROXY_URL else None
        try:
            async with httpx.AsyncClient(proxies=proxies, timeout=httpx.Timeout(120.0)) as client:
                resp = await client.get(url, headers={"User-Agent": UA}, follow_redirects=True)
                if resp.status_code != 200:
                    raise AudioTranscriptionError(
                        f"HTTP {resp.status_code} downloading audio: {url}"
                    )
                content_length = resp.headers.get("Content-Length")
                if content_length and int(content_length) > MAX_SIZE:
                    raise ValueError(
                        f"Audio too large: {int(content_length)} bytes > {MAX_SIZE}"
                    )
                suffix = ".mp3"
                for ext in (".m4a", ".aac", ".ogg", ".wav"):
                    if ext in url.lower():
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
        if AudioTranscriptionService._model is None:
            logger.info(
                f"Loading faster-whisper model: {settings.WHISPER_MODEL_SIZE} "
                f"on {settings.WHISPER_DEVICE}"
            )
            compute_type = "float16" if settings.WHISPER_DEVICE == "cuda" else "int8"
            AudioTranscriptionService._model = WhisperModel(
                settings.WHISPER_MODEL_SIZE,
                device=settings.WHISPER_DEVICE,
                compute_type=compute_type,
            )
            logger.info("faster-whisper model loaded")
        model = AudioTranscriptionService._model
        segments, info = model.transcribe(audio_path, language="en", beam_size=5)
        full_text = " ".join(seg.text for seg in segments).strip()
        logger.info(
            f"Transcription complete: {len(full_text)} chars, "
            f"language={info.language}"
        )
        return full_text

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
