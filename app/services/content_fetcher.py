import logging
import json
from typing import Dict, Any

logger = logging.getLogger(__name__)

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
