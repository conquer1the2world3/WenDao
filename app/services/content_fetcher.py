import asyncio
import logging
import json
from typing import Dict, Any, Optional

from app.core.config import settings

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
            async with aiohttp.ClientSession() as session:
                async with session.get(url, headers=headers, timeout=aiohttp.ClientTimeout(total=15)) as resp:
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

    async def fetch_folo_timeline(self, token: Optional[str] = None, limit: int = 20,
                                   view: Any = None, unread_only: Optional[bool] = None,
                                   cursor: Optional[str] = None) -> Dict[str, Any]:
        """抓取 Folo 时间线"""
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
            payload = {"view": folo_view, "limit": limit}
            if unread_only is not None:
                payload["unreadOnly"] = unread_only
            if cursor is not None:
                payload["pageParam"] = cursor

            async with aiohttp.ClientSession() as session:
                async with session.post(url, json=payload, headers=headers, timeout=aiohttp.ClientTimeout(total=30)) as resp:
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
                        entry_data = entry.get("entries", {})
                        feed_data = entry.get("feeds", {})
                        title = entry_data.get("title", "")
                        if not title:
                            continue
                        url = entry_data.get("url", "")
                        summary = entry_data.get("description", "") or entry_data.get("summary") or ""
                        author = entry_data.get("author", "") or feed_data.get("title", "")
                        feed_title = feed_data.get("title", "")
                        image = ""
                        media = entry_data.get("media", [])
                        if media:
                            image = media[0].get("url", "")
                        entry_id = entry_data.get("id", "")
                        items.append({
                            "entry_id": entry_id,
                            "title": title,
                            "url": url,
                            "author": author,
                            "feed_title": feed_title,
                            "summary": summary[:500],
                            "image": image,
                            "published_at": entry_data.get("publishedAt", ""),
                        })

                    # 计算 next_cursor：如果返回数据量等于 limit，说明可能还有下一页
                    next_cursor = None
                    if data and len(data) == limit:
                        last_published = data[-1].get("entries", {}).get("publishedAt", "")
                        if last_published:
                            next_cursor = last_published

                    return {
                        "success": True,
                        "items": items[:limit],
                        "count": len(items[:limit]),
                        "source": "folo_timeline",
                        "folo_view": folo_view,
                        "next_cursor": next_cursor,
                    }
        except Exception as e:
            logger.error(f"抓取 Folo 时间线失败: {e}")
            return {"success": False, "error": str(e), "items": [], "count": 0}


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
        async with aiohttp.ClientSession() as session:
            async with session.post(url, json={"entryIds": entry_ids}, headers=headers,
                                    timeout=aiohttp.ClientTimeout(total=15)) as resp:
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
            async with aiohttp.ClientSession() as session:
                async with session.request(
                    "DELETE", url,
                    json={"entryId": entry_id},
                    headers=headers,
                    timeout=aiohttp.ClientTimeout(total=15),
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
