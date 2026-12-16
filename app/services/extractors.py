"""SSRF-safe full-text article extractor with Trafilatura lock & stdlib HTML fallback.

Follows Horizon's src/extractors/trafilatura.py pattern:
- Per-hop DNS SSRF validation + 5 MiB bounded streaming download
- Process-wide threading.Lock around trafilatura.extract() to prevent upstream
  lxml HTMLParser native SIGSEGV/SIGABRT crashes under concurrency (adbar/trafilatura#925)
- Zero-dependency stdlib HTMLParser fallback when trafilatura is not installed
"""

from __future__ import annotations

import asyncio
import logging
import re
import threading
from html.parser import HTMLParser
from typing import List, Optional

import aiohttp

from app.core.config import settings
from app.core.url_security import (
    DEFAULT_MAX_REDIRECTS,
    ResponseTooLargeError,
    UnsafeURLError,
    get_allowed_private_hosts,
    is_redirect_status,
    redact_url,
    resolve_redirect_url,
    validate_public_http_url,
)

logger = logging.getLogger(__name__)

DEFAULT_MAX_ARTICLE_BYTES = 5 * 1024 * 1024  # 5 MiB
_EXTRACT_LOCK = threading.Lock()
_SKIP_TAGS = frozenset({"script", "style", "noscript", "svg", "nav", "header", "footer", "aside", "form"})
_BLOCK_TAGS = frozenset({"p", "div", "article", "section", "h1", "h2", "h3", "h4", "h5", "h6", "li", "blockquote", "br", "tr"})


class _StdlibTextExtractor(HTMLParser):
    """Lightweight main-text extractor used when trafilatura is not installed."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._chunks: List[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        t = tag.lower()
        if t in _SKIP_TAGS:
            self._skip_depth += 1
        elif self._skip_depth == 0 and t in _BLOCK_TAGS:
            self._chunks.append("\n")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in _SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
        elif self._skip_depth == 0 and t in _BLOCK_TAGS:
            self._chunks.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0 and data:
            self._chunks.append(data)

    def get_text(self) -> str:
        raw = "".join(self._chunks)
        lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in raw.splitlines()]
        non_empty = [ln for ln in lines if ln]
        return "\n".join(non_empty)


def extract_text_from_html(html_content: str) -> str:
    """Extract clean article text from HTML (Trafilatura with lock if installed, else stdlib fallback)."""
    if not html_content or not html_content.strip():
        return ""
    try:
        import trafilatura  # type: ignore

        with _EXTRACT_LOCK:
            extracted = trafilatura.extract(
                html_content,
                include_comments=False,
                include_tables=True,
                no_fallback=False,
            )
        if extracted and extracted.strip():
            return extracted.strip()
    except ImportError:
        pass
    except Exception as exc:
        logger.debug(f"Trafilatura 正文抽取失败，回退至内置解析器: {exc}")

    parser = _StdlibTextExtractor()
    parser.feed(html_content)
    parser.close()
    return parser.get_text()


async def extract_article_text(
    url: str,
    *,
    timeout_sec: float = 20.0,
    max_bytes: int = DEFAULT_MAX_ARTICLE_BYTES,
) -> Optional[str]:
    """Fetch an article URL safely (SSRF + bounded stream) and extract its main text."""
    allowed_hosts = get_allowed_private_hosts(settings)
    use_proxy = bool(settings.PROXY_URL)
    try:
        current_url = await validate_public_http_url(
            url, allow_private_hosts=allowed_hosts, via_proxy=use_proxy
        )
    except UnsafeURLError as exc:
        logger.warning(f"正文抽取 URL 被安全拦截 ({redact_url(url)}): {exc}")
        return None

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/120.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    }

    try:
        raw_bytes: Optional[bytes] = None
        charset = "utf-8"
        conn = aiohttp.TCPConnector(force_close=True)
        async with aiohttp.ClientSession(connector=conn) as session:
            for hop in range(DEFAULT_MAX_REDIRECTS + 1):
                await validate_public_http_url(
                    current_url, allow_private_hosts=allowed_hosts, via_proxy=use_proxy
                )
                async with session.get(
                    current_url,
                    headers=headers,
                    timeout=aiohttp.ClientTimeout(total=timeout_sec),
                    proxy=settings.PROXY_URL,
                    allow_redirects=False,
                ) as resp:
                    if is_redirect_status(resp.status) and resp.headers.get("Location"):
                        if hop == DEFAULT_MAX_REDIRECTS:
                            return None
                        current_url = resolve_redirect_url(current_url, resp.headers["Location"])
                        continue
                    if resp.status != 200:
                        return None
                    ctype = (resp.headers.get("Content-Type") or "").lower()
                    if ctype and not any(t in ctype for t in ("text/", "html", "xml", "xhtml")):
                        return None
                    cl = resp.headers.get("Content-Length")
                    if cl:
                        try:
                            if int(cl) > max_bytes:
                                raise ResponseTooLargeError("Article exceeds byte limit")
                        except ValueError:
                            pass
                    charset = resp.charset or "utf-8"
                    buf = bytearray()
                    async for chunk in resp.content.iter_chunked(65536):
                        if len(buf) + len(chunk) > max_bytes:
                            raise ResponseTooLargeError("Article stream exceeds byte limit")
                        buf.extend(chunk)
                    raw_bytes = bytes(buf)
                    break

        if not raw_bytes:
            return None
        html_text = raw_bytes.decode(charset, errors="replace")
        extracted = await asyncio.to_thread(extract_text_from_html, html_text)
        return extracted or None
    except (UnsafeURLError, ResponseTooLargeError) as exc:
        logger.warning(f"正文抽取安全拦截 ({redact_url(url)}): {exc}")
        return None
    except Exception as exc:
        logger.debug(f"正文抽取异常 ({redact_url(url)}): {exc}")
        return None
