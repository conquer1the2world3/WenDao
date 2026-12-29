import asyncio
import logging
import json
import re
import time
import uuid
import html as html_lib
from datetime import datetime
from typing import Dict, Any, Optional
from weakref import WeakKeyDictionary

from app.core.config import settings

import aiohttp

def _create_session(**kwargs) -> "aiohttp.ClientSession":
    connector = aiohttp.TCPConnector(force_close=True)
    return aiohttp.ClientSession(connector=connector, **kwargs)


logger = logging.getLogger(__name__)

# FeedViewType 枚举: @folo-services/constants (RSSNext/Folo)
FOLO_VIEW_MAP = {
    "all": -1,
    "articles": 0,
    "article": 0,
    "social_media": 1,
    "socialmedia": 1,
    "social": 1,
    "pictures": 2,
    "image": 2,
    "images": 2,
    "videos": 3,
    "video": 3,
    "audios": 4,
    "audio": 4,
    "notifications": 5,
    "notification": 5,
}

_NON_IMAGE_EXT_RE = re.compile(r"\.(mp4|mov|m4v|webm|mkv|avi|flv|mp3|m4a|aac|ogg|wav|flac|opus)(\?|#|$)", re.I)
_TG_CDN_RE = re.compile(r"^https?://cdn\d*\.telesco\.pe/file/", re.I)
_TG_CDN_INLINE_RE = re.compile(r"https?://cdn\d*\.telesco\.pe/file/[^\s\"'<>)]+", re.I)
_TG_POST_RE = re.compile(r"^https://t\.me/([A-Za-z0-9_]+)/(\d+)", re.I)
_TG_PHOTO_RE = re.compile(
    r"tgme_widget_message_photo[^>]*background-image:url\('(https://cdn\d*\.telesco\.pe/file/[^']+)'\)"
)
_TG_MSG_SPLIT_RE = re.compile(r'(?=<div class="tgme_widget_message[ "])')
_TG_CDN_BROKEN_STATUS = {403, 404, 410}


def is_tg_cdn_image_url(url: str) -> bool:
    return bool(url and _TG_CDN_RE.match(url.strip()))


def rewrite_tg_cdn_image_url(url: str, proxy_template: Optional[str] = None) -> str:
    """将易过期且国内不可达的 Telegram CDN (cdn*.telesco.pe) 图床地址通过代理缓存重写。"""
    src = (url or "").strip()
    if not src or not is_tg_cdn_image_url(src):
        return src
    tpl = settings.TG_IMAGE_PROXY_TEMPLATE if proxy_template is None else proxy_template
    if not tpl:
        return src
    from urllib.parse import quote
    return tpl.format(url=quote(src, safe=""))
# 文章正文 HTML 上限：Telegraph 页面总上限 64KB，留足余量给节点 JSON
FOLO_ARTICLE_HTML_LIMIT = 200_000


def html_to_text(html_content: str) -> str:
    """把 Folo 的 content 字段（HTML）转成纯文本"""
    if not html_content:
        return ""
    text = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", html_content)
    text = re.sub(r"(?i)<li[^>]*>", "\n- ", text)
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    text = re.sub(r"(?i)</(p|div|h[1-6]|tr|blockquote|pre)\s*>", "\n\n", text)
    text = re.sub(r"(?s)<[^>]+>", "", text)
    text = html_lib.unescape(text)
    text = re.sub(r"[ \t\xa0]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def pick_folo_images(media: list) -> list:
    """从 Folo media 列表挑出所有能渲染的图片，跳过视频/音频（视频取封面）

    Telegram 相册贴文会带多张 photo，只取第一张会导致「明明好几张只显示一张」。
    """
    images: list = []
    for m in (media or []):
        if not isinstance(m, dict):
            continue
        mtype = (m.get("type") or "").lower()
        url = m.get("url") or ""
        if mtype == "photo":
            candidate = url
        elif mtype == "video":
            candidate = m.get("preview_image_url") or ""
            if not candidate.startswith("http"):
                continue
        else:
            if not url or _NON_IMAGE_EXT_RE.search(url):
                continue
            candidate = url
        if candidate and candidate not in images:
            images.append(candidate)
    return images


def extract_telegram_post_images(page_html: str, channel: str, post_id: str) -> list:
    """只从 t.me/s/<channel>/<post_id> 页面里提取「目标消息」的图片。

    t.me/s 预览页会带出前后约 20 条消息，直接在整页里 search 第一张图，
    会把相邻消息的图片算到当前条目上（多篇新闻共用同一张错图）。
    这里按消息块切分，只保留 data-post 精确匹配的那一块，并保留相册的全部图片。
    """
    if not page_html:
        return []
    marker = f'data-post="{channel}/{post_id}"'
    for block in _TG_MSG_SPLIT_RE.split(page_html):
        if marker not in block:
            continue
        images: list = []
        for match in _TG_PHOTO_RE.finditer(block):
            url = match.group(1)
            if url not in images:
                images.append(url)
        return images
    return []

def normalize_folo_view(view: Any) -> int:
    if view is None:
        return -1
    if isinstance(view, int):
        return view
    if isinstance(view, str):
        try:
            return int(view)
        except ValueError:
            key = view.lower().strip()
            if key in FOLO_VIEW_MAP:
                return FOLO_VIEW_MAP[key]
            logger.warning(f"未知 Folo view: {view}，回退 all")
            return -1
    return -1


class ContentFetcher:
    """内容抓取服务"""

    async def fetch_zhihu_hotlist(self, limit: int = 20) -> Dict[str, Any]:
        """抓取知乎热榜"""
        try:
            import aiohttp
            url = f"https://api.zhihu.com/topstory/hot-lists/total?limit={limit}"
            headers = {
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/120.0.0.0 Safari/537.36"
                ),
                "Accept": "application/json, text/plain, */*",
                "Referer": "https://www.zhihu.com/hot",
            }
            async with _create_session() as session:
                async with session.get(url, headers=headers, timeout=aiohttp.ClientTimeout(total=15), proxy=settings.PROXY_URL) as resp:
                    if resp.status != 200:
                        text = await resp.text()
                        logger.error(f"知乎API返回非200状态: {resp.status}, {text[:200]}")
                        return {"success": False, "error": f"HTTP {resp.status}"}

                    raw = await resp.json()
                    items = []
                    for item in raw.get("data", []):
                        target = item.get("target", {})
                        title = target.get("title", "")
                        if not title:
                            continue
                        detail = item.get("detail_text", "")
                        raw_url = target.get("url", "")
                        if "api.zhihu.com" in raw_url:
                            raw_url = raw_url.replace("api.zhihu.com/questions/", "www.zhihu.com/question/")
                        children = item.get("children", [])
                        image = children[0].get("thumbnail", "") if children else ""
                        excerpt = target.get("excerpt", "") or ""
                        items.append({
                            "title": title,
                            "url": raw_url,
                            "hot": detail or "",
                            "image": image,
                            "summary": excerpt[:300],
                        })

                    return {
                        "success": True,
                        "items": items[:limit],
                        "count": len(items[:limit]),
                        "source": "zhihu_hotlist",
                    }
        except Exception as e:
            logger.error(f"抓取知乎热榜失败: {e}")
            return {"success": False, "error": str(e), "items": [], "count": 0}

    async def _refresh_telegram_images(self, items: list) -> int:
        """修复 Telegram CDN 失效的图片地址

        Telegram 的 file URL 会轮换，Folo 存的是旧地址，推送时直接裂图。
        先 HEAD 校验，失效的再抓该条消息自己的预览页取新 URL。

        注意：t.me/s 预览页包含前后约 20 条消息，必须按 data-post 定位目标消息块，
        否则会把相邻新闻的图片错挂到本条（多篇内容共用同一张错图）。
        """
        targets = []
        for it in items:
            images = it.get("images")
            if images is None:
                legacy = it.get("image") or ""
                images = [legacy] if legacy else []
            cdn_images = [u for u in images if _TG_CDN_RE.match(u or "")]
            html_cdn = _TG_CDN_INLINE_RE.findall(it.get("content_html") or "")
            for u in html_cdn:
                if u not in cdn_images:
                    cdn_images.append(u)
            if not cdn_images:
                continue
            m = _TG_POST_RE.match(it.get("url") or "")
            if m:
                targets.append((it, cdn_images, m.group(1), m.group(2)))
        if not targets:
            return 0

        sem = asyncio.Semaphore(8)
        fixed = 0

        async def handle(it, cdn_images, channel, post_id):
            nonlocal fixed
            async with sem:
                broken = False
                for url in cdn_images:
                    try:
                        resp = await session.head(
                            url, timeout=aiohttp.ClientTimeout(total=12),
                            proxy=settings.PROXY_URL, allow_redirects=True,
                        )
                        if resp.status != 200:
                            broken = True
                            break
                    except Exception:
                        # HEAD 异常/超时同样触发 t.me/s 刷新，避免把不可达旧链接带进 Telegraph
                        broken = True
                        break
                if not broken:
                    return
                fresh: list = []
                try:
                    page = await session.get(
                        f"https://t.me/s/{channel}/{post_id}",
                        timeout=aiohttp.ClientTimeout(total=20),
                        proxy=settings.PROXY_URL,
                    )
                    fresh = extract_telegram_post_images(await page.text(), channel, post_id)
                except Exception:
                    fresh = []
                if fresh:
                    it["images"] = fresh
                    it["image"] = fresh[0]
                    if it.get("content_html") and cdn_images:
                        html_body = it["content_html"]
                        for idx, old_u in enumerate(cdn_images):
                            replacement = fresh[idx] if idx < len(fresh) else fresh[0]
                            html_body = html_body.replace(old_u, replacement)
                        it["content_html"] = html_body
                    fixed += 1
                else:
                    # 目标消息本身没有图（或取不到）→ 宁可无图，也不挂别条新闻的图
                    it["images"] = []
                    it["image"] = ""
                    if it.get("content_html") and cdn_images:
                        html_body = it["content_html"]
                        for old_u in cdn_images:
                            html_body = html_body.replace(old_u, "")
                        it["content_html"] = html_body
                it["image_refreshed"] = True

        async with _create_session() as session:
            await asyncio.gather(*[handle(*t) for t in targets], return_exceptions=True)
        if fixed:
            logger.info(f"Folo 图片地址修复: {fixed}/{len(targets)} 条失效的 Telegram 图已换新")
        return fixed

    async def fetch_folo_timeline(self, token: Optional[str] = None, limit: int = 20,
                                   view: Any = None, unread_only: Optional[bool] = None,
                                   cursor: Optional[str] = None,
                                   required_unread: Optional[int] = None) -> Dict[str, Any]:
        """抓取 Folo 时间线

        Args:
            required_unread: 需要收集的未读条目数量。提供时循环获取直到收集够或无更多数据。
        """
        folo_token = token or settings.FOLO_TOKEN
        if not folo_token:
            return {"success": False, "error": "Folo token 未配置", "items": [], "count": 0}

        try:
            import aiohttp
            url = f"{settings.FOLO_API_URL}/entries"
            headers = {
                "Authorization": f"Bearer {folo_token}",
                "Cookie": f"__Secure-better-auth.session_token={folo_token}; better-auth.session_token={folo_token}",
                "Content-Type": "application/json",
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/120.0.0.0 Safari/537.36"
                ),
            }
            folo_view = normalize_folo_view(view)

            if required_unread is None:
                result = await self._fetch_folo_timeline_single(
                    url=url, headers=headers, folo_view=folo_view,
                    limit=limit, unread_only=unread_only, cursor=cursor,
                )
                if result.get("success"):
                    await self._refresh_telegram_images(result.get("items", []))
                return result

            all_items = []
            current_cursor = cursor
            last_next_cursor = None
            max_retries = 3

            for _ in range(max_retries):
                result = await self._fetch_folo_timeline_single(
                    url=url, headers=headers, folo_view=folo_view,
                    limit=limit, unread_only=unread_only, cursor=current_cursor,
                )
                if not result.get("success"):
                    return result

                items = result.get("items", [])
                all_items.extend(items)
                last_next_cursor = result.get("next_cursor")

                if len(all_items) >= required_unread:
                    break
                if not last_next_cursor:
                    break
                current_cursor = last_next_cursor

            final_items = all_items[:required_unread]
            await self._refresh_telegram_images(final_items)

            return {
                "success": True,
                "items": final_items,
                "count": len(final_items),
                "source": "folo_timeline",
                "folo_view": folo_view,
                "next_cursor": last_next_cursor,
            }
        except Exception as e:
            logger.error(f"抓取 Folo 时间线失败: {e}")
            return {"success": False, "error": str(e), "items": [], "count": 0}

    async def _fetch_folo_timeline_single(self, url: str, headers: dict, folo_view: int,
                                           limit: int, unread_only: Optional[bool],
                                           cursor: Optional[str]) -> Dict[str, Any]:
        """单次 Folo API 请求（内部方法）"""
        import aiohttp
        
        # 构建请求参数
        payload = {"view": folo_view, "limit": limit}
        if unread_only is not None:
            payload["unreadOnly"] = unread_only
        if cursor is not None:
            payload["pageParam"] = cursor
        
        # 所有 Folo 视图使用 read:false 参数，让 API 只返回未读条目
        # Folo 网站使用此参数，经测试对所有视图有效
        payload["read"] = False
        # 不带 withContent 时 API 只返回约 140 字符的 description 摘要，带上才有完整正文
        payload["withContent"] = True

        async with _create_session() as session:
            async with session.post(url, json=payload, headers=headers, timeout=aiohttp.ClientTimeout(total=30), proxy=settings.PROXY_URL) as resp:
                if resp.status != 200:
                    text = await resp.text()
                    logger.error(f"Folo API 返回非200状态: {resp.status}, {text[:200]}")
                    return {"success": False, "error": f"HTTP {resp.status}"}

                raw = await resp.json()
                if raw.get("code") != 0:
                    logger.error(f"Folo API 返回错误: {raw}")
                    return {"success": False, "error": raw.get("message", "API错误")}

                data = raw.get("data", [])
                items = []
                for entry in data:
                    # FOLO API 的 unreadOnly 参数不可靠，客户端按 entry.read 过滤
                    if entry.get("read") is True:
                        continue
                    entry_data = entry.get("entries", {})
                    feed_data = entry.get("feeds", {})
                    title = entry_data.get("title", "")
                    if not title:
                        continue
                    entry_url = entry_data.get("url", "")
                    raw_content = entry_data.get("content") or ""
                    summary = html_to_text(raw_content)
                    if not summary:
                        summary = entry_data.get("description", "") or entry_data.get("summary") or ""
                    content_html = ""
                    if folo_view == 0 and raw_content:
                        content_html = raw_content[:FOLO_ARTICLE_HTML_LIMIT]
                    author = entry_data.get("author", "") or feed_data.get("title", "")
                    feed_title = feed_data.get("title", "")
                    images = pick_folo_images(entry_data.get("media"))
                    image = images[0] if images else ""
                    entry_id = entry_data.get("id", "")
                    audio_url = ""
                    for att in (entry_data.get("attachments") or []):
                        mime = (att.get("mime_type") or att.get("mimeType") or "").lower()
                        att_url = att.get("url") or att.get("href") or ""
                        if "audio" in mime or any(
                            att_url.lower().endswith(ext)
                            for ext in (".mp3", ".m4a", ".aac", ".ogg", ".wav")
                        ):
                            audio_url = att_url
                            break
                    if not audio_url:
                        for enc in (entry_data.get("enclosures") or []):
                            mime = (enc.get("mime_type") or enc.get("type") or "").lower()
                            enc_url = enc.get("url") or enc.get("href") or ""
                            if "audio" in mime or any(
                                enc_url.lower().endswith(ext)
                                for ext in (".mp3", ".m4a", ".aac", ".ogg", ".wav")
                            ):
                                audio_url = enc_url
                                break
                    items.append({
                        "entry_id": entry_id,
                        "title": title,
                        "url": entry_url,
                        "author": author,
                        "feed_title": feed_title,
                        "summary": summary,
                        "image": image,
                        "images": images,
                        "content_html": content_html,
                        "audio_url": audio_url,
                        "published_at": entry_data.get("publishedAt", ""),
                    })

                next_cursor = None
                if data and len(data) == limit:
                    last_published = data[-1].get("entries", {}).get("publishedAt", "")
                    if last_published:
                        next_cursor = last_published

                return {
                    "success": True,
                    "items": items[:limit],
                    "count": len(items),
                    "source": "folo_timeline",
                    "folo_view": folo_view,
                    "next_cursor": next_cursor,
                }


async def mark_folo_read(entry_ids: list, token: Optional[str] = None) -> bool:
    """标记 Folo 条目为已读 (POST /reads)"""
    folo_token = token or settings.FOLO_TOKEN
    if not folo_token or not entry_ids:
        return False
    try:
        import aiohttp
        url = f"{settings.FOLO_API_URL}/reads"
        headers = {
            "Authorization": f"Bearer {folo_token}",
            "Cookie": f"__Secure-better-auth.session_token={folo_token}; better-auth.session_token={folo_token}",
            "Content-Type": "application/json",
        }
        async with _create_session() as session:
            async with session.post(url, json={"entryIds": entry_ids}, headers=headers,
                                    timeout=aiohttp.ClientTimeout(total=15), proxy=settings.PROXY_URL) as resp:
                if resp.status == 200:
                    logger.info(f"Folo 标记已读成功: {len(entry_ids)} 条")
                    return True
                text = await resp.text()
                logger.warning(f"Folo 标记已读失败: {resp.status} {text[:200]}")
                return False
    except Exception as e:
        logger.warning(f"Folo 标记已读异常: {e}")
        return False


async def mark_folo_unread(entry_ids: list, token: Optional[str] = None) -> int:
    """并发标记 Folo 条目为未读 (DELETE /reads)

    Folo API 的 DELETE /reads 一次只接受单个 entryId（payload 为 {"entryId": "..."}），
    提交 {"entryIds": [...]} 会返回 422 Unprocessable content。
    因此用 asyncio.gather 并发扇出 N 个请求，N 条几乎和 1 条一样快。

    返回成功数量。
    """
    folo_token = token or settings.FOLO_TOKEN
    if not folo_token or not entry_ids:
        return 0
    import aiohttp
    url = f"{settings.FOLO_API_URL}/reads"
    headers = {
        "Authorization": f"Bearer {folo_token}",
        "Cookie": f"__Secure-better-auth.session_token={folo_token}; better-auth.session_token={folo_token}",
        "Content-Type": "application/json",
    }

    async def _mark_one(entry_id: str) -> bool:
        try:
            async with _create_session() as session:
                async with session.request(
                    "DELETE", url,
                    json={"entryId": entry_id},
                    headers=headers,
                    timeout=aiohttp.ClientTimeout(total=15),
                    proxy=settings.PROXY_URL,
                ) as resp:
                    if resp.status == 200:
                        return True
                    text = await resp.text()
                    logger.warning(f"Folo 标记未读失败: {entry_id} {resp.status} {text[:200]}")
                    return False
        except Exception as e:
            logger.warning(f"Folo 标记未读异常: {entry_id} {e}")
            return False

    results = await asyncio.gather(*[_mark_one(eid) for eid in entry_ids])
    success = sum(1 for r in results if r)
    logger.info(f"Folo 批量标记未读完成: {success}/{len(entry_ids)} 条")
    return success


def _decode_lingowhale_jwt(token: str) -> dict:
    """解码语鲸 JWT payload (不验证签名)"""
    if not token or token.count(".") < 2:
        return {}
    try:
        import base64
        payload_b64 = token.split(".")[1]
        payload_b64 += "=" * (-len(payload_b64) % 4)
        raw = base64.urlsafe_b64decode(payload_b64.encode("ascii"))
        return json.loads(raw.decode("utf-8"))
    except Exception as e:
        logger.debug(f"语鲸 JWT 解析失败: {e}")
        return {}


# 语鲸 API 必需请求头 (基于浏览器抓包验证):
#   access-token + auth-token + b-id(必须稳定) + u-id(从 JWT.Pid 派生) + web-site=web
# 缺一即返回 code=10010 'login id token failure'
def _build_lingowhale_auth_headers() -> dict:
    """构造语鲸 API 请求头"""
    token = settings.LINGOWHALE_TOKEN
    if not token:
        return {}
    auth_token = settings.LINGOWHALE_AUTH_TOKEN or token
    b_id = settings.LINGOWHALE_B_ID
    if not b_id:
        logger.warning("LINGOWHALE_B_ID 未配置, 语鲸 API 将返回 10010")

    claims = _decode_lingowhale_jwt(token)
    u_id = claims.get("Pid", "")

    headers = {
        "Content-Type": "application/json",
        "accept": "application/json, text/plain, */*",
        "accept-language": "zh-CN,zh;q=0.9,en;q=0.8,en-GB;q=0.7,en-US;q=0.6",
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/143.0.0.0 Safari/537.36"
        ),
        "access-token": token,
        "auth-token": auth_token,
        "web-site": "web",
        "origin": "https://lingowhale.com",
        "referer": "https://lingowhale.com/",
    }
    if b_id:
        headers["b-id"] = b_id
    if u_id:
        headers["u-id"] = u_id
    if settings.LINGOWHALE_GUEST_ID:
        headers["guest-id"] = settings.LINGOWHALE_GUEST_ID
    if settings.LINGOWHALE_TRACE_ID:
        headers["trace-id"] = settings.LINGOWHALE_TRACE_ID
    return headers


def _resolve_lingowhale_user_id(user_id: Optional[str]) -> Optional[str]:
    """解析 user_id: 参数 > LINGOWHALE_USER_ID > access-token JWT.Uid"""
    if user_id:
        return user_id
    if settings.LINGOWHALE_USER_ID:
        return settings.LINGOWHALE_USER_ID
    claims = _decode_lingowhale_jwt(settings.LINGOWHALE_TOKEN)
    return claims.get("Uid")


def _mask_token(token: str) -> str:
    if not token:
        return ""
    if len(token) <= 12:
        return "***"
    return f"{token[:4]}...{token[-4:]}"


def set_lingowhale_credentials(
    token: Optional[str] = None,
    auth_token: Optional[str] = None,
    b_id: Optional[str] = None,
    user_id: Optional[str] = None,
    guest_id: Optional[str] = None,
    trace_id: Optional[str] = None,
    persist: bool = False,
) -> Dict[str, Any]:
    """动态设置语鲸凭证, 立即生效, 可选持久化到 .env

    Args:
        token: access-token JWT (提供则更新)
        auth_token: auth-token JWT (None=不改, 空串=同 token)
        b_id: 浏览器 ID (提供则更新)
        user_id: 用户 ID (None=不改, ""=清除)
        guest_id: 浏览器 guest-id (提供则更新; 语鲸服务端用它做辅助设备验证, 缺了可能 10010)
        trace_id: trace-id (可选, 浏览器请求头 trace-id)
        persist: True 时把变更写入 .env 文件
    """
    updated: Dict[str, str] = {}
    if token is not None:
        if not token or token.count(".") != 2:
            return {"success": False, "error": "token 格式无效 (应为 JWT 三段式)", "updated": {}}
        claims = _decode_lingowhale_jwt(token)
        if not claims:
            return {"success": False, "error": "token JWT 解析失败", "updated": {}}
        settings.LINGOWHALE_TOKEN = token
        updated["LINGOWHALE_TOKEN"] = _mask_token(token)
        if auth_token is None:
            settings.LINGOWHALE_AUTH_TOKEN = token
            updated["LINGOWHALE_AUTH_TOKEN"] = _mask_token(token)
        if not user_id and claims.get("Uid"):
            settings.LINGOWHALE_USER_ID = claims["Uid"]
            updated["LINGOWHALE_USER_ID"] = claims["Uid"]
    if auth_token is not None:
        settings.LINGOWHALE_AUTH_TOKEN = auth_token or (token or settings.LINGOWHALE_TOKEN)
        updated["LINGOWHALE_AUTH_TOKEN"] = _mask_token(settings.LINGOWHALE_AUTH_TOKEN)
    if b_id is not None:
        if not b_id:
            return {"success": False, "error": "b_id 不能为空", "updated": updated}
        settings.LINGOWHALE_B_ID = b_id
        updated["LINGOWHALE_B_ID"] = b_id
    if user_id is not None:
        settings.LINGOWHALE_USER_ID = user_id
        if user_id:
            updated["LINGOWHALE_USER_ID"] = user_id
        else:
            updated["LINGOWHALE_USER_ID"] = "(cleared)"
    if guest_id is not None:
        settings.LINGOWHALE_GUEST_ID = guest_id
        if guest_id:
            updated["LINGOWHALE_GUEST_ID"] = guest_id
        else:
            updated["LINGOWHALE_GUEST_ID"] = ""
            updated["LINGOWHALE_GUEST_ID"] = "(cleared)"
    if trace_id is not None:
        settings.LINGOWHALE_TRACE_ID = trace_id
        if trace_id:
            updated["LINGOWHALE_TRACE_ID"] = trace_id
        else:
            settings.LINGOWHALE_TRACE_ID = ""
            updated["LINGOWHALE_TRACE_ID"] = "(cleared)"

    if not updated:
        return {"success": False, "error": "未提供任何字段 (至少传 token / b_id 之一)", "updated": {}}

    if persist:
        try:
            _persist_credentials_to_env(updated)
        except Exception as e:
            logger.error(f"持久化到 .env 失败: {e}")
            return {"success": False, "error": f"持久化失败: {e}", "updated": updated}

    return {"success": True, "updated": updated}


def _persist_credentials_to_env(updated_keys: Dict[str, str]) -> None:
    """把更新过的 key 原子写入 .env (保留其他键，防止中断写坏文件)"""
    import os
    import tempfile

    env_path = os.path.abspath(".env")
    env_dir = os.path.dirname(env_path) or "."
    real_values = {k: getattr(settings, k) for k in updated_keys.keys() if hasattr(settings, k)}
    lines: list = []
    if os.path.exists(env_path):
        with open(env_path, "r", encoding="utf-8") as f:
            lines = f.readlines()
    seen: set = set()
    new_lines: list = []
    for line in lines:
        key = line.split("=", 1)[0].strip()
        if key in real_values:
            val = real_values[key]
            quoted = f'"{val}"' if (val and any(c in val for c in [" ", "#"])) else val
            new_lines.append(f"{key}={quoted}\n")
            seen.add(key)
        else:
            new_lines.append(line)
    for key, val in real_values.items():
        if key in seen:
            continue
        quoted = f'"{val}"' if (val and any(c in val for c in [" ", "#"])) else val
        new_lines.append(f"{key}={quoted}\n")

    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=env_dir, prefix=".env.", suffix=".tmp", delete=False
        ) as tf:
            tmp_path = tf.name
            tf.writelines(new_lines)
            tf.flush()
            os.fsync(tf.fileno())
        try:
            os.chmod(tmp_path, 0o600)
        except OSError:
            pass
        os.replace(tmp_path, env_path)
    except Exception:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        raise


class LingowhaleAPIError(Exception):
    def __init__(self, message: str, code: Optional[int] = None):
        super().__init__(message)
        self.code = code


LINGOWHALE_RETRYABLE_AUTH_CODES = {988, 10010}
LINGOWHALE_FATAL_AUTH_CODES = {986, 987, 995}
_lingowhale_refresh_locks: "WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]" = WeakKeyDictionary()


def _get_lingowhale_refresh_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _lingowhale_refresh_locks.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _lingowhale_refresh_locks[loop] = lock
    return lock


def _can_auto_refresh_lingowhale() -> bool:
    """检查是否具备自动续期语鲸 token 的条件（已启用且存在未过期的 auth-token JWT）。"""
    if not settings.LINGOWHALE_AUTO_REFRESH:
        return False
    auth_token = (settings.LINGOWHALE_AUTH_TOKEN or "").strip()
    if not auth_token:
        return False
    claims = _decode_lingowhale_jwt(auth_token)
    if not claims or "exp" not in claims:
        return False
    try:
        return int(claims["exp"]) > int(time.time())
    except (TypeError, ValueError):
        return False


def _should_proactively_refresh_lingowhale() -> bool:
    """判断当前是否应主动续期（access-token 或 auth-token 临期/已过期，或缺失 access-token）。"""
    if not _can_auto_refresh_lingowhale():
        return False
    now = int(time.time())
    threshold = max(0, int(settings.LINGOWHALE_REFRESH_THRESHOLD_DAYS)) * 86400

    auth_claims = _decode_lingowhale_jwt(settings.LINGOWHALE_AUTH_TOKEN)
    if int(auth_claims["exp"]) - now <= threshold:
        return True

    token = (settings.LINGOWHALE_TOKEN or "").strip()
    if not token:
        return True
    tok_claims = _decode_lingowhale_jwt(token)
    # 非标准 JWT / 测试假 token 不触发主动网络续期，避免干扰单元测试
    if not tok_claims or "exp" not in tok_claims:
        return False
    try:
        return int(tok_claims["exp"]) - now <= threshold
    except (TypeError, ValueError):
        return False


def _build_lingowhale_passport_headers() -> dict:
    """构造语鲸 Passport 续期接口请求头（对齐 frontend 92357/65133）"""
    token = settings.LINGOWHALE_TOKEN or ""
    auth_token = settings.LINGOWHALE_AUTH_TOKEN or ""
    claims = _decode_lingowhale_jwt(token) or _decode_lingowhale_jwt(auth_token)
    u_id = claims.get("Pid", "")
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/plain, */*",
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/143.0.0.0 Safari/537.36"
        ),
        "Auth-Token": auth_token,
        "Access-Token": token or auth_token,
        "Trace-Id": settings.LINGOWHALE_TRACE_ID or uuid.uuid4().hex[:21],
        "Origin": "https://lingowhale.com",
        "Referer": "https://lingowhale.com/",
    }
    if u_id:
        headers["U-Id"] = u_id
    if settings.LINGOWHALE_B_ID:
        headers["B-Id"] = settings.LINGOWHALE_B_ID
    if settings.LINGOWHALE_GUEST_ID:
        headers["Guest-Id"] = settings.LINGOWHALE_GUEST_ID
    return headers


async def refresh_lingowhale_tokens(persist: bool = True, force: bool = False) -> Dict[str, Any]:
    """调用语鲸 Passport 官方续期接口刷新 access-token / auth-token / b-id。

    并发安全（带双检锁）；成功后立即更新内存 settings，并尽最大努力原子写入 .env。
    """
    auth_token = (settings.LINGOWHALE_AUTH_TOKEN or "").strip()
    if not auth_token:
        return {"success": False, "error": "LINGOWHALE_AUTH_TOKEN 未配置，无法自动续期", "expired": True}

    auth_claims = _decode_lingowhale_jwt(auth_token)
    if not auth_claims or "exp" not in auth_claims:
        return {"success": False, "error": "LINGOWHALE_AUTH_TOKEN 不是有效 JWT，无法自动续期", "expired": True}
    if int(auth_claims["exp"]) <= int(time.time()):
        return {"success": False, "error": "LINGOWHALE_AUTH_TOKEN 已过期，需重新登录获取", "expired": True}

    token_before = settings.LINGOWHALE_TOKEN
    auth_before = settings.LINGOWHALE_AUTH_TOKEN

    async with _get_lingowhale_refresh_lock():
        # 双检：若等待锁期间已有其他协程完成刷新，直接复用新凭证，避免重复旋转 b-id
        if settings.LINGOWHALE_TOKEN != token_before or settings.LINGOWHALE_AUTH_TOKEN != auth_before:
            return {
                "success": True,
                "skipped": True,
                "reason": "already_refreshed",
                "expiration": check_lingowhale_token_expiration(),
            }
        if not force and not _should_proactively_refresh_lingowhale():
            return {
                "success": True,
                "skipped": True,
                "reason": "token_still_fresh",
                "expiration": check_lingowhale_token_expiration(),
            }

        url = f"{settings.LINGOWHALE_PASSPORT_URL.rstrip('/')}/api/user/refresh_token"
        headers = _build_lingowhale_passport_headers()
        try:
            async with _create_session() as session:
                async with session.post(
                    url,
                    json={},
                    headers=headers,
                    timeout=aiohttp.ClientTimeout(total=15),
                    proxy=settings.PROXY_URL,
                ) as resp:
                    text = await resp.text()
                    if resp.status != 200:
                        logger.error(f"语鲸 token 续期 HTTP 异常: {resp.status}, {text[:200]}")
                        return {"success": False, "error": f"续期 HTTP {resp.status}"}
                    try:
                        raw = json.loads(text)
                    except json.JSONDecodeError as e:
                        logger.error(f"语鲸 token 续期响应解析失败: {e}, {text[:200]}")
                        return {"success": False, "error": f"续期 JSON 解析失败: {e}"}
        except Exception as e:
            logger.error(f"调用语鲸 token 续期接口失败: {e}")
            return {"success": False, "error": f"续期请求失败: {e}"}

        code = raw.get("code") if isinstance(raw, dict) else None
        msg = (raw.get("msg") if isinstance(raw, dict) else "") or ""
        if code != 0:
            expired = code in LINGOWHALE_FATAL_AUTH_CODES
            logger.error(f"语鲸 token 续期业务错误: code={code}, msg={msg}")
            return {
                "success": False,
                "error": f"语鲸续期失败: {msg or f'code={code}'} (code={code})",
                "code": code,
                "expired": expired,
            }

        data = raw.get("data") or {}
        new_access = (data.get("access_token") or "").strip() if isinstance(data, dict) else ""
        if not new_access:
            return {"success": False, "error": "语鲸续期响应缺少 access_token"}
        new_auth = (data.get("auth_token") or "").strip() or None
        new_b_id = (data.get("b_id") or "").strip() or None

        save_res = set_lingowhale_credentials(
            token=new_access,
            auth_token=new_auth,
            b_id=new_b_id,
            persist=persist,
        )
        persisted = bool(persist and save_res.get("success"))
        if persist and not save_res.get("success"):
            # set_lingowhale_credentials 已更新内存 settings，仅写入 .env 失败时降级继续可用
            logger.warning(f"语鲸 token 已在内存更新但写入 .env 失败: {save_res.get('error')}")

        exp_info = check_lingowhale_token_expiration()
        at_exp = (exp_info.get("access_token") or {}).get("expires_at")
        au_exp = (exp_info.get("auth_token") or {}).get("expires_at")
        logger.info(
            f"语鲸 token 自动续期成功 (persisted={persisted}): "
            f"access-token -> {at_exp}, auth-token -> {au_exp}"
        )
        return {
            "success": True,
            "skipped": False,
            "persisted": persisted,
            "updated": save_res.get("updated", {}),
            "expiration": exp_info,
        }


async def ensure_lingowhale_tokens_valid(persist: bool = True) -> Dict[str, Any]:
    """确保语鲸凭证处于有效/非临期状态（临期或已过期且可续期时自动刷新）。"""
    if _should_proactively_refresh_lingowhale():
        return await refresh_lingowhale_tokens(persist=persist, force=False)
    return {
        "success": True,
        "skipped": True,
        "reason": "no_refresh_needed_or_unavailable",
        "expiration": check_lingowhale_token_expiration(),
    }


def _check_lingowhale_response(payload: dict) -> dict:
    if not isinstance(payload, dict):
        raise LingowhaleAPIError(f"语鲸响应非 JSON 对象: {type(payload).__name__}")
    code = payload.get("code")
    if code != 0:
        msg = payload.get("msg") or f"code={code}"
        raise LingowhaleAPIError(f"语鲸 API 错误: {msg} (code={code})", code=code if isinstance(code, int) else None)
    data = payload.get("data")
    if data is None:
        raise LingowhaleAPIError("语鲸响应缺少 data 字段")
    return data


async def _lingowhale_api_post(
    path: str,
    *,
    json_body: Optional[Dict[str, Any]] = None,
    params: Optional[Dict[str, Any]] = None,
    timeout_sec: int = 20,
) -> Dict[str, Any]:
    """统一的语鲸 API POST 调用：支持请求前主动续期，以及遇 10010/988/401 时自动续期并重试一次。"""
    if _should_proactively_refresh_lingowhale():
        await refresh_lingowhale_tokens(persist=True, force=False)

    url = f"{settings.LINGOWHALE_API_URL.rstrip('/')}/{path.lstrip('/')}"
    for attempt in range(2):
        headers = _build_lingowhale_auth_headers()
        if not headers:
            return {"success": False, "error": "语鲸 token 未配置 (LINGOWHALE_TOKEN)", "data": None}
        req_kwargs: Dict[str, Any] = {
            "headers": headers,
            "timeout": aiohttp.ClientTimeout(total=timeout_sec),
            "proxy": settings.PROXY_URL,
        }
        if json_body is not None:
            req_kwargs["json"] = json_body
        if params is not None:
            req_kwargs["params"] = params

        async with _create_session() as session:
            async with session.post(url, **req_kwargs) as resp:
                text = await resp.text()
                if resp.status == 401 and attempt == 0 and _can_auto_refresh_lingowhale():
                    logger.warning(f"语鲸 {path} 返回 HTTP 401，尝试自动续期后重试")
                    rr = await refresh_lingowhale_tokens(persist=True, force=True)
                    if rr.get("success"):
                        continue
                if resp.status != 200:
                    logger.error(f"语鲸 {path} 返回非200状态: {resp.status}, {text[:200]}")
                    return {"success": False, "error": f"HTTP {resp.status}", "data": None}
                try:
                    raw = json.loads(text)
                except json.JSONDecodeError as e:
                    logger.error(f"语鲸 {path} JSON 解析失败: {e}, {text[:200]}")
                    return {"success": False, "error": f"JSON 解析失败: {e}", "data": None}

        try:
            data = _check_lingowhale_response(raw)
            return {"success": True, "data": data, "error": None}
        except LingowhaleAPIError as e:
            if (
                attempt == 0
                and e.code in LINGOWHALE_RETRYABLE_AUTH_CODES
                and _can_auto_refresh_lingowhale()
            ):
                logger.warning(f"语鲸 {path} 遇认证错误 (code={e.code})，尝试自动续期后重试")
                rr = await refresh_lingowhale_tokens(persist=True, force=True)
                if rr.get("success"):
                    continue
            logger.error(f"语鲸 {path} 失败: {e}")
            return {"success": False, "error": str(e), "data": None}

    return {"success": False, "error": "语鲸请求重试耗尽", "data": None}


async def fetch_lingowhale_daily(user_id: Optional[str] = None,
                                cursor: Optional[str] = None,
                                limit: int = 10) -> Dict[str, Any]:
    """抓取语鲸每日专属日报列表 (lingowhale_daily/list)"""
    if not settings.LINGOWHALE_TOKEN and _can_auto_refresh_lingowhale():
        await refresh_lingowhale_tokens(persist=True, force=False)
    token = settings.LINGOWHALE_TOKEN
    if not token:
        return {"success": False, "error": "语鲸 token 未配置 (LINGOWHALE_TOKEN)", "items": [], "count": 0}
    uid = _resolve_lingowhale_user_id(user_id)
    if not uid:
        return {"success": False, "error": "语鲸 user_id 未知 (配置 LINGOWHALE_USER_ID 或在 access-token JWT 中含 Uid)", "items": [], "count": 0}
    if not settings.LINGOWHALE_B_ID:
        return {"success": False, "error": "语鲸 b-id 未配置 (LINGOWHALE_B_ID, 浏览器 F12 复制)", "items": [], "count": 0}

    try:
        payload: Dict[str, Any] = {"user_id": uid, "limit": limit}
        if cursor is not None:
            payload["cursor"] = cursor

        res = await _lingowhale_api_post("lingowhale_daily/list", json_body=payload, timeout_sec=20)
        if not res.get("success"):
            return {"success": False, "error": res.get("error") or "请求失败", "items": [], "count": 0}
        data = res["data"]

        daily_list = data.get("daily_list") or []
        items = []
        for entry in daily_list[:limit] if limit else daily_list:
            title = entry.get("title", "")
            rec_reason = entry.get("rec_reason", "")
            upper_time = entry.get("upper_time", 0)
            daily_id = entry.get("daily_id", "")
            surface_url = entry.get("surface_url", "")
            voice_url = entry.get("voice_play_address", "")
            user_sub_channel_cnt = entry.get("user_sub_channel_cnt", 0)
            sub_channel_update_cnt = entry.get("sub_channel_update_cnt", 0)
            group_topic_cnt = entry.get("group_topic_cnt", 0)
            user_obj = entry.get("user") or {}
            items.append({
                "title": title,
                "url": "",
                "daily_id": daily_id,
                "summary": rec_reason,
                "image": surface_url,
                "voice_url": voice_url,
                "published_at": upper_time,
                "user_sub_channel_cnt": user_sub_channel_cnt,
                "sub_channel_update_cnt": sub_channel_update_cnt,
                "group_topic_cnt": group_topic_cnt,
                "user_nickname": user_obj.get("user_nickname", ""),
            })

        return {
            "success": True,
            "items": items,
            "count": len(items),
            "source": "lingowhale_daily",
            "next_cursor": data.get("cursor") or None,
            "has_more": bool(data.get("has_more")),
            "subscribe_count": data.get("subscribe_count", 0),
            "has_trigger_daily": bool(data.get("has_trigger_daily")),
        }
    except Exception as e:
        logger.error(f"抓取语鲸每日日报失败: {e}")
        return {"success": False, "error": str(e), "items": [], "count": 0}


async def fetch_lingowhale_daily_all(
    user_id: Optional[str] = None,
    page_size: int = 20,
    max_pages: int = 50,
    include_detail: bool = False,
    detail_max_pages: int = 0,
) -> Dict[str, Any]:
    """分页拉取所有语鲸日报 (自动跟随 cursor 直到 has_more=False)

    Args:
        user_id: 覆盖 LINGOWHALE_USER_ID
        page_size: 每页条数 (服务端上限未知, 默认 20)
        max_pages: 列表分页最大页数 (防失控, 默认 50)
        include_detail: 是否顺带拉每条日报详情
        detail_max_pages: 详情拉取的最大日报数 (0=全部; include_detail=True 时生效, 防 N+1 过载)
    """
    all_items: list = []
    cursor: Optional[str] = None
    pages_fetched = 0
    final_has_more = False
    final_subscribe_count = 0
    last_error: Optional[str] = None

    for _ in range(max_pages):
        result = await fetch_lingowhale_daily(
            user_id=user_id, cursor=cursor, limit=page_size,
        )
        if not result.get("success"):
            last_error = result.get("error")
            break
        all_items.extend(result.get("items", []))
        pages_fetched += 1
        final_has_more = bool(result.get("has_more"))
        final_subscribe_count = result.get("subscribe_count", 0)
        if not final_has_more or not result.get("next_cursor"):
            break
        cursor = result.get("next_cursor")

    if include_detail and all_items:
        target = all_items
        if detail_max_pages and detail_max_pages > 0:
            target = all_items[:detail_max_pages]
        for entry in target:
            daily_id = entry.get("daily_id", "")
            if not daily_id:
                continue
            detail = await fetch_lingowhale_daily_detail(daily_id)
            if detail.get("success"):
                detail_data = detail.get("data") or {}
                inner = detail_data.get("lingowhale_daily") or detail_data
                entry["detail"] = detail_data
                entry["blocks"] = inner.get("blocks") or []
                entry["columnar_blocks"] = inner.get("columnar_blocks") or []
                entry["voice_play_address"] = inner.get("voice_play_address") or entry.get("voice_url", "")
                entry["has_read"] = inner.get("has_read", entry.get("has_read", False))
                rec_reason = (inner.get("rec_reason") or "").strip()
                if rec_reason or inner.get("blocks"):
                    entry["summary"] = _flatten_lingowhale_detail_to_summary(
                        inner, fallback=rec_reason[:80] if rec_reason else "",
                    )
                entry["rec_reason"] = rec_reason
                entry["theme_groups"] = _build_lingowhale_theme_groups(inner, daily_id=daily_id)

    return {
        "success": True,
        "items": all_items,
        "count": len(all_items),
        "source": "lingowhale_daily",
        "pages_fetched": pages_fetched,
        "has_more": final_has_more,
        "subscribe_count": final_subscribe_count,
        "error": last_error,
    }


def _build_lingowhale_theme_groups(inner: Dict[str, Any], daily_id: str = "") -> list:
    """从语鲸详情 (blocks) 提取结构化的 theme → entries, 供 Telegraph 页面渲染

    返回: [{"theme": str, "entries": [{"title", "source", "content", "image", "entry_id", "url"}]}, ...]
    """
    groups: list = []
    for block in inner.get("blocks") or []:
        theme = (block.get("theme") or "").strip()
        if not theme:
            continue
        entries: list = []
        for content in block.get("contents") or []:
            for e in content.get("entry_list") or []:
                title = (e.get("bold_content") or "").strip()
                body = (e.get("content") or "").strip()
                source = (e.get("name") or "").strip()
                entry_id = (e.get("entry_id") or "").strip()
                image = ""
                surfaces = e.get("surface_url") or []
                if isinstance(surfaces, list) and surfaces:
                    # 使用最后一张图: 单图条目是频道头像(仅此可用),
                    # 多图条目最后一张更可能是文章配图而非头像
                    image = surfaces[-1]
                elif isinstance(surfaces, str):
                    image = surfaces
                if not title and not body:
                    continue
                if title and body and title == body:
                    body = ""
                entry_url = ""
                if daily_id and entry_id:
                    entry_url = f"https://lingowhale.com/reader/web/{entry_id}?return=%2Fdaily-report%3Fdaily_id%3D{daily_id}"
                entries.append({
                    "title": title,
                    "source": source,
                    "content": body,
                    "image": image,
                    "entry_id": entry_id,
                    "entry_type": e.get("entry_type"),
                    "url": entry_url,
                })
        if entries:
            groups.append({"theme": theme, "entries": entries})
    return groups


def render_lingowhale_categorized_text(items: list) -> str:
    """聚合所有 items 的 theme_groups, 输出按主题分类、每条新闻一句话总结的纯文本

    供 use_ai=False (skip_ai) 的 ai_summary / Telegram 预览使用
    """
    merged: list = []
    seen_themes: dict = {}
    for entry in items or []:
        for grp in entry.get("theme_groups") or []:
            theme = grp.get("theme", "")
            if not theme:
                continue
            if theme not in seen_themes:
                bucket = {"theme": theme, "entries": []}
                seen_themes[theme] = bucket
                merged.append(bucket)
            for e in grp.get("entries") or []:
                seen_themes[theme]["entries"].append(e)

    if not merged:
        title_lines = []
        for entry in items or []:
            t = (entry.get("title") or "").strip()
            if t:
                title_lines.append(f"• {t}")
        if title_lines:
            return "\n".join(title_lines)
        return "今日暂无专属日报"

    lines: list = []
    for grp in merged:
        lines.append(f"【{grp['theme']}】")
        for e in grp["entries"]:
            title = e.get("title", "").rstrip("。. ")
            body = e.get("content", "").rstrip()
            if title and body and title.rstrip("。.") == body.split("。")[0]:
                line = f"• {title}"
            elif title:
                line = f"• {title} — {body[:60]}" if body else f"• {title}"
            else:
                line = f"• {body[:80]}"
            lines.append(line)
        lines.append("")
    return "\n".join(lines).rstrip()


def flatten_lingowhale_dailies_to_items(
    daily_items: list,
    source_name: str = "语鲸日报",
) -> list:
    """将语鲸日报列表（嵌套 theme_groups）拆平为标准单篇条目，供综合资讯池跨源去重与统一评分。"""
    flat: list = []
    for daily in daily_items or []:
        daily_id = (daily.get("daily_id") or "").strip()
        published_at = daily.get("published_at")
        theme_groups = daily.get("theme_groups") or []
        if not theme_groups and daily.get("blocks"):
            theme_groups = _build_lingowhale_theme_groups(daily, daily_id=daily_id)

        if not theme_groups:
            title = (daily.get("title") or "").strip()
            summary = (daily.get("summary") or daily.get("rec_reason") or "").strip()
            if title or summary:
                flat.append({
                    "title": title or source_name,
                    "url": "",
                    "summary": summary,
                    "content": summary,
                    "image": daily.get("image") or "",
                    "feed_title": source_name,
                    "source_type": "lingowhale",
                    "daily_id": daily_id,
                    "published_at": published_at,
                })
            continue

        for grp in theme_groups:
            theme = (grp.get("theme") or "").strip()
            for e in grp.get("entries") or []:
                title = (e.get("full_title") or e.get("title") or "").strip()
                body = (e.get("content") or "").strip()
                full_content = (e.get("full_content") or "").strip()
                content_html = (e.get("content_html") or "").strip()
                orig_url = (e.get("orig_url") or "").strip()
                reader_url = (e.get("url") or "").strip()
                primary_url = orig_url or reader_url
                viewpoints = [str(v).strip() for v in (e.get("viewpoints") or []) if str(v).strip()]
                author = (e.get("author") or e.get("source") or "").strip()
                entry_id = (e.get("entry_id") or "").strip()

                if not title and not body and not full_content:
                    continue
                heading = title or body[:80]
                if viewpoints:
                    brief = "；".join(viewpoints[:3])
                elif body:
                    brief = body
                else:
                    brief = full_content[:300]

                item: Dict[str, Any] = {
                    "title": heading,
                    "url": primary_url,
                    "link": primary_url,
                    "summary": brief,
                    "content": full_content or body or brief,
                    "image": (e.get("image") or "").strip(),
                    "author": author,
                    "feed_title": f"{source_name} · {theme}" if theme else source_name,
                    "source_type": "lingowhale",
                    "category": theme or "lingowhale",
                    "ai_tags": [theme] if theme else [],
                    "published_at": published_at,
                }
                if content_html:
                    item["content_html"] = content_html
                if viewpoints:
                    item["viewpoints"] = viewpoints
                if reader_url and orig_url and reader_url != orig_url:
                    item["fallback_url"] = reader_url
                if entry_id:
                    item["lingowhale_entry_id"] = entry_id
                if daily_id:
                    item["lingowhale_daily_id"] = daily_id
                flat.append(item)
    return flat


def _flatten_lingowhale_detail_to_summary(
    inner: Dict[str, Any], fallback: str = "",
) -> str:
    """将语鲸详情 (blocks/columnar_blocks/rec_reason) 拍平为 AI 可读的纯文本.

    列表接口的 summary 只是 25 字摘要 (如 "你已获悉来自 11 个频道、52 篇文章的核心信息"),
    真实内容藏在 detail.blocks[i].contents[j].entry_list[k] 里. 此函数把结构化数据
    压成一段自然语言, 供后续 _process_lingowhale_subscription 的 AI 摘要步骤使用.
    """
    parts: list = []

    columnar = inner.get("columnar_blocks") or []
    if columnar:
        pct_lines = [f"{b.get('theme','')} {b.get('percent','')}%" for b in columnar if b.get("theme")]
        if pct_lines:
            parts.append("主题分布: " + " | ".join(pct_lines))

    for block in inner.get("blocks") or []:
        theme = (block.get("theme") or "").strip()
        if not theme:
            continue
        parts.append(f"\n【{theme}】")
        for content in block.get("contents") or []:
            for entry in content.get("entry_list") or []:
                bold = (entry.get("bold_content") or "").strip()
                body = (entry.get("content") or "").strip()
                name = (entry.get("name") or "").strip()
                line = ""
                if bold:
                    line += f"• {bold}"
                if name and name != bold:
                    line += f" ({name})" if line else f"• {name}"
                if body:
                    sep = " — " if line else "• "
                    line += f"{sep}{body}"
                if line:
                    parts.append(line)

    if not parts and fallback:
        return fallback
    return "\n".join(parts)


async def fetch_lingowhale_daily_detail(daily_id: str) -> Dict[str, Any]:
    """抓取语鲸每日日报详情 (lingowhale_daily/get)"""
    if not settings.LINGOWHALE_TOKEN and _can_auto_refresh_lingowhale():
        await refresh_lingowhale_tokens(persist=True, force=False)
    if not settings.LINGOWHALE_TOKEN:
        return {"success": False, "error": "语鲸 token 未配置 (LINGOWHALE_TOKEN)", "data": None}
    if not daily_id:
        return {"success": False, "error": "daily_id 不能为空", "data": None}
    if not settings.LINGOWHALE_B_ID:
        return {"success": False, "error": "语鲸 b-id 未配置 (LINGOWHALE_B_ID)", "data": None}

    try:
        return await _lingowhale_api_post(
            "lingowhale_daily/get",
            json_body={"daily_id": daily_id},
            timeout_sec=20,
        )
    except Exception as e:
        logger.error(f"抓取语鲸每日日报详情失败: {e}")
        return {"success": False, "error": str(e), "data": None}


async def fetch_lingowhale_entry_detail(entry_id: str) -> Dict[str, Any]:
    """抓取语鲸单篇文章完整正文与原文链接 (POST /lingowhale/v1/entry_detail/get)"""
    if not settings.LINGOWHALE_TOKEN and _can_auto_refresh_lingowhale():
        await refresh_lingowhale_tokens(persist=True, force=False)
    if not settings.LINGOWHALE_TOKEN or not entry_id or not settings.LINGOWHALE_B_ID:
        return {"success": False, "error": "语鲸凭证或 entry_id 缺失", "data": None}
    try:
        api_res = await _lingowhale_api_post(
            "entry_detail/get",
            params={"entry_id": entry_id},
            timeout_sec=15,
        )
        if not api_res.get("success"):
            return {"success": False, "error": api_res.get("error") or "请求失败", "data": None}
        data = api_res["data"]
        res = data.get("resource") or {}
        if not isinstance(res, dict):
            return {"success": False, "error": "缺少 resource 字段", "data": None}
        author_obj = res.get("author") or {}
        author_name = author_obj.get("name", "") if isinstance(author_obj, dict) else str(author_obj or "")
        multimedia = res.get("multimedia") or {}
        surface_img = multimedia.get("surface_img", "") if isinstance(multimedia, dict) else ""
        viewpoints = res.get("viewpoint") or []
        if not isinstance(viewpoints, list):
            viewpoints = []
        return {
            "success": True,
            "data": {
                "entry_id": res.get("entry_id") or entry_id,
                "title": (res.get("title") or "").strip(),
                "orig_url": (res.get("orig_url") or "").strip(),
                "author": author_name.strip(),
                "full_content": (res.get("content") or "").strip(),
                "content_html": (res.get("html") or "")[:FOLO_ARTICLE_HTML_LIMIT],
                "viewpoints": [str(v).strip() for v in viewpoints if str(v).strip()],
                "image": surface_img.strip(),
            },
        }
    except Exception as e:
        logger.debug(f"抓取语鲸单篇详情失败 ({entry_id}): {e}")
        return {"success": False, "error": str(e), "data": None}


async def enrich_lingowhale_items_fulltext(
    items: list,
    *,
    max_entries: int = 40,
    concurrency: int = 5,
) -> int:
    """并发为语鲸日报 theme_groups 中的单篇文章补齐全文、HTML 与真实原文链接。"""
    targets: list = []
    for daily in items or []:
        for grp in daily.get("theme_groups") or []:
            for e in grp.get("entries") or []:
                eid = (e.get("entry_id") or "").strip()
                # entry_type == 53 为多篇聚合话题卡片，无单篇 entry_detail
                if not eid or e.get("entry_type") == 53:
                    continue
                targets.append(e)
                if len(targets) >= max_entries:
                    break
            if len(targets) >= max_entries:
                break
        if len(targets) >= max_entries:
            break

    if not targets:
        return 0

    sem = asyncio.Semaphore(max(1, concurrency))
    fetched = 0

    async def _fill_one(entry: Dict[str, Any]) -> None:
        nonlocal fetched
        async with sem:
            detail = await fetch_lingowhale_entry_detail(entry["entry_id"])
        if not detail.get("success") or not detail.get("data"):
            return
        d = detail["data"]
        if d.get("full_content"):
            entry["full_content"] = d["full_content"]
        if d.get("content_html"):
            entry["content_html"] = d["content_html"]
        if d.get("orig_url"):
            entry["orig_url"] = d["orig_url"]
        if d.get("title") and not entry.get("full_title"):
            entry["full_title"] = d["title"]
        if d.get("author") and not entry.get("source"):
            entry["source"] = d["author"]
        elif d.get("author"):
            entry["author"] = d["author"]
        if d.get("viewpoints"):
            entry["viewpoints"] = d["viewpoints"]
        if d.get("image") and not entry.get("image"):
            entry["image"] = d["image"]
        fetched += 1

    await asyncio.gather(*[_fill_one(e) for e in targets], return_exceptions=True)
    if fetched:
        logger.info(f"语鲸全文补齐完成: {fetched}/{len(targets)} 篇")
    return fetched


def check_lingowhale_token_expiration() -> Dict[str, Any]:
    """检查语鲸 token 过期状态"""
    result = {
        "access_token": {"configured": False, "expired": False, "expires_at": None, "days_remaining": None},
        "auth_token": {"configured": False, "expired": False, "expires_at": None, "days_remaining": None},
        "auto_refresh_enabled": bool(settings.LINGOWHALE_AUTO_REFRESH),
        "can_auto_refresh": _can_auto_refresh_lingowhale(),
        "needs_warning": False,
        "warning_message": "",
    }

    now = int(time.time())
    warning_days = max(0, int(settings.LINGOWHALE_REFRESH_THRESHOLD_DAYS))

    token = settings.LINGOWHALE_TOKEN
    if token:
        claims = _decode_lingowhale_jwt(token)
        if claims and "exp" in claims:
            exp = claims["exp"]
            days_remaining = (exp - now) // 86400
            result["access_token"] = {
                "configured": True,
                "expired": now > exp,
                "expires_at": datetime.fromtimestamp(exp).isoformat(),
                "days_remaining": days_remaining,
            }
        else:
            result["access_token"]["configured"] = True
            result["access_token"]["expired"] = True

    auth_token = settings.LINGOWHALE_AUTH_TOKEN
    if auth_token:
        claims = _decode_lingowhale_jwt(auth_token)
        if claims and "exp" in claims:
            exp = claims["exp"]
            days_remaining = (exp - now) // 86400
            result["auth_token"] = {
                "configured": True,
                "expired": now > exp,
                "expires_at": datetime.fromtimestamp(exp).isoformat(),
                "days_remaining": days_remaining,
            }
        else:
            result["auth_token"]["configured"] = True
            result["auth_token"]["expired"] = True

    warnings = []

    at = result["access_token"]
    if at["configured"]:
        if at["expired"]:
            warnings.append("access-token 已过期")
        elif at["days_remaining"] is not None and at["days_remaining"] <= warning_days:
            warnings.append(f"access-token 将在 {at['days_remaining']} 天后过期")

    auth = result["auth_token"]
    if auth["configured"]:
        if auth["expired"]:
            warnings.append("auth-token 已过期")
        elif auth["days_remaining"] is not None and auth["days_remaining"] <= warning_days:
            warnings.append(f"auth-token 将在 {auth['days_remaining']} 天后过期")

    result["needs_warning"] = bool(warnings)
    if warnings:
        hint = (
            "自动续期已启用且 auth-token 有效，下次任务或手动调用 /api/v1/lingowhale/refresh 将自动刷新。"
            if result["can_auto_refresh"]
            else "自动续期不可用或 auth-token 已失效，请重新登录 lingowhale.com → F12 → Network 复制 access-token / auth-token / b-id（或 POST /api/v1/lingowhale/credentials）。"
        )
        result["warning_message"] = (
            "⚠️ 语鲸 Token 状态异常：\n"
            + "\n".join(f"• {w}" for w in warnings)
            + f"\n\n{hint}"
        )

    return result


# ============ 通用 RSS 订阅（自部署 RSSHub / 任意 RSS/Atom 源） ============

def resolve_rss_feed_url(config: Dict[str, Any]) -> Optional[str]:
    """从订阅 config 解析完整 feed URL。

    优先级：feed_url（完整地址，任意 RSS/Atom 或 RSSHub 路由全地址）>
    rsshub_route（路由路径，自动拼 settings.RSSHUB_BASE_URL，如 v2ex/topics/latest）。
    """
    feed_url = (config.get("feed_url") or "").strip()
    if feed_url:
        return feed_url
    route = (config.get("rsshub_route") or "").strip().lstrip("/")
    if route:
        return f"{settings.RSSHUB_BASE_URL.rstrip('/')}/{route}"
    return None


def _rss_entry_id(entry: dict) -> str:
    """条目稳定标识：guid/id > link > title（用于轮询去重）"""
    for key in ("id", "guid", "link"):
        val = entry.get(key)
        if val:
            return str(val).strip()
    return (entry.get("title") or "").strip()


def _strip_html(text: str, max_len: int = 500) -> str:
    """去 HTML 标签并截断（feed summary/description 经常是 HTML）"""
    import re
    s = re.sub(r"<[^>]+>", " ", text or "")
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) > max_len:
        s = s[:max_len] + "..."
    return s


def _parse_rss_xml(
    raw: bytes,
    limit: int,
    response_headers: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """feedparser 解析（同步操作，调用方放到线程池执行，传入 HTTP 响应头以准确识别编码）"""
    import feedparser
    if response_headers:
        parsed = feedparser.parse(raw, response_headers=response_headers)
    else:
        parsed = feedparser.parse(raw)
    feed_title = (parsed.feed.get("title") or "").strip()
    items = []
    for entry in parsed.entries[:limit]:
        link = (entry.get("link") or "").strip()
        items.append({
            "id": _rss_entry_id(entry),
            "title": (entry.get("title") or "").strip(),
            "link": link,
            "url": link,
            "published": (entry.get("published") or entry.get("updated") or "").strip(),
            "author": (entry.get("author") or "").strip(),
            "summary": _strip_html(entry.get("summary") or entry.get("description") or ""),
        })
    return {
        "feed_title": feed_title,
        "items": items,
        "bozo": bool(parsed.bozo),
        "bozo_error": str(parsed.bozo_exception) if parsed.bozo else "",
    }


_RSS_GLOBAL_SLOTS: Optional[asyncio.Semaphore] = None
_RSS_HOST_LOCKS: Dict[str, asyncio.Lock] = {}
_RSS_RATE_LIMIT_RETRIES = 3


def _get_rss_concurrency_primitives(host: str) -> tuple[asyncio.Lock, asyncio.Semaphore]:
    global _RSS_GLOBAL_SLOTS
    if _RSS_GLOBAL_SLOTS is None:
        _RSS_GLOBAL_SLOTS = asyncio.Semaphore(3)
    lock = _RSS_HOST_LOCKS.get(host)
    if lock is None:
        lock = asyncio.Lock()
        _RSS_HOST_LOCKS[host] = lock
    return lock, _RSS_GLOBAL_SLOTS


def _parse_retry_after(header_val: Optional[str], attempt: int) -> float:
    """解析 HTTP 429 Retry-After（支持数字秒与 HTTP-date），上限 60 秒。"""
    if header_val:
        raw = header_val.strip()
        try:
            return max(0.5, min(float(raw), 60.0))
        except ValueError:
            try:
                from email.utils import parsedate_to_datetime
                from datetime import datetime, timezone
                dt = parsedate_to_datetime(raw)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                delta = (dt - datetime.now(timezone.utc)).total_seconds()
                return max(0.5, min(delta, 60.0))
            except Exception:
                pass
    return min(15.0 * attempt, 60.0)


async def fetch_rss_feed(feed_url: str, limit: int = 10) -> Dict[str, Any]:
    """抓取任意 RSS/Atom 源（含自部署 RSSHub 路由全地址）。

    加固策略（借鉴 Horizon RSSScraper）：
    - SSRF 逐跳校验 + 响应体积上限保护
    - Per-Host Lock 先于全局 Semaphore 获取，避免单域名 429 退避饿死其他域名
    - 支持 HTTP 429 Retry-After 重试（数字秒 + HTTP-date）
    - 传递 response_headers 给 feedparser 提升编码解析准确度
    """
    from urllib.parse import urlsplit
    from app.core.url_security import (
        DEFAULT_MAX_FEED_BYTES,
        DEFAULT_MAX_REDIRECTS,
        ResponseTooLargeError,
        UnsafeURLError,
        get_allowed_private_hosts,
        is_redirect_status,
        redact_url,
        resolve_redirect_url,
        validate_public_http_url,
    )

    allowed_hosts = get_allowed_private_hosts(settings)
    use_proxy = bool(settings.PROXY_URL)
    try:
        current_url = await validate_public_http_url(
            feed_url, allow_private_hosts=allowed_hosts, via_proxy=use_proxy
        )
    except UnsafeURLError as e:
        logger.warning(f"RSS URL 被安全策略拦截 ({redact_url(feed_url)}): {e}")
        return {"success": False, "error": f"不安全的 RSS 地址: {e}"}

    host_key = (urlsplit(current_url).hostname or "default").lower()
    host_lock, global_slots = _get_rss_concurrency_primitives(host_key)

    try:
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/120.0.0.0 Safari/537.36"
            ),
            "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml, */*",
        }
        raw: Optional[bytes] = None
        resp_headers: Dict[str, str] = {}

        async with host_lock, global_slots:
            async with _create_session() as session:
                for attempt in range(1, _RSS_RATE_LIMIT_RETRIES + 1):
                    rate_limited = False
                    url_cursor = current_url
                    for hop in range(DEFAULT_MAX_REDIRECTS + 1):
                        await validate_public_http_url(
                            url_cursor, allow_private_hosts=allowed_hosts, via_proxy=use_proxy
                        )
                        async with session.get(
                            url_cursor,
                            headers=headers,
                            timeout=aiohttp.ClientTimeout(total=25),
                            proxy=settings.PROXY_URL,
                            allow_redirects=False,
                        ) as resp:
                            if is_redirect_status(resp.status) and resp.headers.get("Location"):
                                if hop == DEFAULT_MAX_REDIRECTS:
                                    return {"success": False, "error": "RSS 抓取失败: 重定向次数过多"}
                                url_cursor = resolve_redirect_url(
                                    url_cursor, resp.headers["Location"]
                                )
                                continue
                            if resp.status == 429 and attempt < _RSS_RATE_LIMIT_RETRIES:
                                wait_sec = _parse_retry_after(resp.headers.get("Retry-After"), attempt)
                                logger.warning(
                                    f"RSS 遭遇 429 限流 ({redact_url(url_cursor)})，等待 {wait_sec:.1f}s 后重试 ({attempt}/{_RSS_RATE_LIMIT_RETRIES})"
                                )
                                await asyncio.sleep(wait_sec)
                                rate_limited = True
                                break
                            if resp.status != 200:
                                text = await resp.text()
                                logger.error(
                                    f"RSS 抓取返回非 200 ({redact_url(url_cursor)}): {resp.status}, {text[:200]}"
                                )
                                return {"success": False, "error": f"RSS 抓取失败: HTTP {resp.status}"}
                            content_length = resp.headers.get("Content-Length")
                            if content_length:
                                try:
                                    if int(content_length) > DEFAULT_MAX_FEED_BYTES:
                                        raise ResponseTooLargeError(
                                            f"RSS 响应体积超限 ({content_length} > {DEFAULT_MAX_FEED_BYTES})"
                                        )
                                except ValueError:
                                    pass
                            resp_headers = dict(resp.headers)
                            buf = bytearray()
                            async for chunk in resp.content.iter_chunked(65536):
                                if len(buf) + len(chunk) > DEFAULT_MAX_FEED_BYTES:
                                    raise ResponseTooLargeError(
                                        f"RSS 响应体积超过 {DEFAULT_MAX_FEED_BYTES} 字节限制"
                                    )
                                buf.extend(chunk)
                            raw = bytes(buf)
                            break
                    if not rate_limited:
                        break
        if raw is None:
            return {"success": False, "error": "RSS 抓取失败: 重定向次数过多"}
        parsed = await asyncio.to_thread(_parse_rss_xml, raw, limit, resp_headers)
        if not parsed["items"] and parsed["bozo"]:
            return {"success": False, "error": f"RSS 解析失败: {parsed['bozo_error'][:200]}"}
        return {
            "success": True,
            "items": parsed["items"],
            "count": len(parsed["items"]),
            "source": "rss",
            "feed_title": parsed["feed_title"],
        }
    except (UnsafeURLError, ResponseTooLargeError) as e:
        logger.warning(f"RSS 安全拦截 ({redact_url(feed_url)}): {e}")
        return {"success": False, "error": f"RSS 抓取被拦截: {e}"}
    except Exception as e:
        logger.error(f"RSS 抓取异常 {redact_url(feed_url)[:80]}: {e}")
        return {"success": False, "error": f"RSS 抓取异常: {str(e)[:200]}"}
