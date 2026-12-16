import asyncio
import hashlib
import logging
from typing import Dict, Any

from app.core.redis_client import redis_client
from app.core.config import settings
from app.models.subscription import Subscription, SubscriptionStatus
from app.services.content_fetcher import (
    ContentFetcher,
    enrich_lingowhale_items_fulltext,
    fetch_lingowhale_daily,
    fetch_lingowhale_daily_all,
    fetch_lingowhale_daily_detail,
    fetch_rss_feed,
    normalize_folo_view,
    render_lingowhale_categorized_text,
    resolve_rss_feed_url,
)
from app.services.audio_transcription import AudioTranscriptionService, AudioTranscriptionError
from app.services.dedup_service import deduplicate_items_by_url, filter_unseen_items, normalize_url

logger = logging.getLogger(__name__)

class SubscriptionService:
    """订阅服务"""

    content_fetcher = ContentFetcher()
    
    async def create_subscription(self, subscription_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        创建订阅
        
        Args:
            subscription_data: 订阅数据
            
        Returns:
            包含处理结果的字典
        """
        try:
            # 将订阅加入队列
            success = await redis_client.enqueue_subscription(subscription_data)
            
            if success:
                # 设置初始状态
                subscription_id = subscription_data.get("id")
                if subscription_id:
                    await redis_client.set_subscription_status(
                        subscription_id,
                        SubscriptionStatus.PENDING.value
                    )
                    
                return {
                    "success": True,
                    "message": "订阅创建成功",
                    "data": subscription_data
                }
            else:
                return {
                    "success": False,
                    "error": "订阅创建失败：无法加入队列"
                }
                
        except asyncio.CancelledError:
            logger.error("创建订阅被取消")
            return {"success": False, "error": "创建订阅被取消"}
        except Exception as e:
            logger.error(f"创建订阅失败: {e}")
            return {
                "success": False,
                "error": f"创建订阅失败: {str(e)}"
            }
    
    async def process_subscription(self, subscription_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        处理订阅
        
        Args:
            subscription_data: 订阅数据
            
        Returns:
            包含处理结果的字典
        """
        subscription_id = subscription_data.get("id")
        
        try:
            # 更新状态为处理中
            await redis_client.set_subscription_status(
                subscription_id,
                SubscriptionStatus.PROCESSING.value
            )
            
            # 根据订阅类型进行不同的处理
            subscription_type = subscription_data.get("type", "custom")
            
            if subscription_type == "news":
                result = await self._process_news_subscription(subscription_data)
            elif subscription_type == "weather":
                result = await self._process_weather_subscription(subscription_data)
            elif subscription_type == "stock":
                result = await self._process_stock_subscription(subscription_data)
            elif subscription_type == "reminder":
                result = await self._process_reminder_subscription(subscription_data)
            elif subscription_type == "monitoring":
                result = await self._process_monitoring_subscription(subscription_data)
            elif subscription_type == "folo":
                result = await self._process_folo_subscription(subscription_data)
            elif subscription_type == "rss":
                result = await self._process_rss_subscription(subscription_data)
            elif subscription_type == "lingowhale":
                # 别名兼容：自动映射到 news + source=lingowhale_daily
                subscription_data["type"] = "news"
                subscription_data.setdefault("config", {}).setdefault("source", "lingowhale_daily")
                result = await self._process_news_subscription(subscription_data)
            else:
                result = await self._process_custom_subscription(subscription_data)
            
            # 仅在处理成功时设置状态为已完成
            if result.get("success"):
                await redis_client.set_subscription_status(
                    subscription_id,
                    SubscriptionStatus.COMPLETED.value
                )

            return result
            
        except asyncio.CancelledError:
            logger.error(f"处理订阅 {subscription_id} 被取消")
            await redis_client.set_subscription_status(
                subscription_id,
                SubscriptionStatus.FAILED.value,
                {"error": "订阅处理被取消", "reason": "cancelled"}
            )
            return {"success": False, "error": "订阅处理被取消"}
        except Exception as e:
            logger.error(f"处理订阅 {subscription_id} 失败: {e}")
            await redis_client.set_subscription_status(
                subscription_id,
                SubscriptionStatus.FAILED.value,
                {"error": str(e)}
            )
            return {
                "success": False,
                "error": f"处理订阅失败: {str(e)}"
            }
    
    async def _process_news_subscription(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """处理新闻订阅（根据 source 分发）"""
        config = data.get("config", {})
        source = config.get("source", "zhihu_hotlist")
        
        if source == "lingowhale_daily":
            return await self._process_lingowhale_daily(data)
        elif source == "zhihu_hotlist":
            return await self._process_zhihu_hotlist(data)
        else:
            return {"success": False, "error": f"未知的 news source: {source}"}
    
    async def _process_zhihu_hotlist(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """处理知乎热榜订阅"""
        config = data.get("config") or {}
        subscription_id = data.get("id", "")
        result = await self.content_fetcher.fetch_zhihu_hotlist(limit=20)
        if result.get("success"):
            items = deduplicate_items_by_url(result.get("items", []))
            if config.get("dedup_seen") and subscription_id:
                items = await filter_unseen_items(
                    subscription_id,
                    items,
                    key_suffix="zhihu_seen",
                    id_extractor=lambda it: normalize_url(it.get("url", "")) or it.get("title", ""),
                    ttl_seconds=7 * 24 * 3600,
                )
                if not items:
                    return {
                        "success": True,
                        "needs_notification": False,
                        "data": {
                            "source": "知乎热榜",
                            "total": 0,
                            "items": [],
                            "summary": "暂无新热榜话题",
                        },
                    }
            # 若启用评分筛选，保留更多候选供 Pass-1 评分后再截断
            has_scoring = bool(config.get("enable_scoring")) or (config.get("score_threshold") is not None)
            if not has_scoring:
                cap = int(config.get("max_items") or 10)
                items = items[:cap]
            display_list = [f"{i+1}. {item['title']}" for i, item in enumerate(items)]
            return {
                "success": True,
                "needs_notification": True,
                "data": {
                    "source": "知乎热榜",
                    "total": len(items),
                    "items": items,
                    "summary": "\n".join(display_list),
                }
            }
        return {
            "success": False,
            "needs_notification": False,
            "error": result.get("error", "抓取失败"),
        }
    
    FOLO_VIEW_CATEGORY = {
        0: "article",
        1: "social",
        4: "audio",
        5: "notification",
    }

    async def _process_folo_subscription(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """处理 Folo 订阅"""
        config = data.get("config", {})
        token = config.get("folo_token") or None
        folo_view_raw = config.get("folo_view")
        folo_view = normalize_folo_view(folo_view_raw)
        view_category = self.FOLO_VIEW_CATEGORY.get(folo_view, "default")
        cursor = config.get("cursor")

        folo_limit = config.get("folo_limit")
        if folo_limit is not None:
            try:
                limit = int(folo_limit)
            except (ValueError, TypeError):
                limit = None
        else:
            limit = None

        if limit is None:
            if view_category == "article":
                limit = 5
            elif view_category == "audio":
                limit = 1
            else:
                limit = 50
        unread_only = True

        result = await self.content_fetcher.fetch_folo_timeline(
            token=token, limit=limit, view=folo_view, unread_only=unread_only,
            cursor=cursor, required_unread=limit,
        )
        if result.get("success"):
            items = result.get("items", [])
            if view_category != "audio":
                items = deduplicate_items_by_url(items)
            next_cursor = result.get("next_cursor")
            source_name = data.get("name", "Folo 时间线")

            if view_category == "audio":
                transcription_svc = AudioTranscriptionService()
                for item in items:
                    audio_url = item.get("audio_url", "")
                    if not audio_url:
                        continue
                    cache_key = "audio:transcription:" + hashlib.md5(audio_url.encode()).hexdigest()
                    try:
                        cached = await redis_client.get_cache(cache_key)
                        if cached and cached.get("text"):
                            item["transcription"] = cached["text"]
                            logger.info(f"Transcription cache hit: {audio_url[:60]}")
                        else:
                            logger.info(f"Transcribing audio: {audio_url[:60]}")
                            text = await transcription_svc.transcribe_from_url(audio_url)
                            item["transcription"] = text
                            await redis_client.set_cache(cache_key, {"text": text}, 7 * 24 * 3600)
                    except (AudioTranscriptionError, ValueError) as e:
                        logger.warning(f"Audio transcription failed for {audio_url[:60]}: {e}")
                    except Exception as e:
                        logger.warning(f"Unexpected transcription error: {e}")

            if view_category == "audio":
                from app.services.ai_service import AIService
                ai_svc = AIService()
                for item in items:
                    text = item.get("transcription", "")
                    if not text:
                        continue
                    cache_key = "audio:full_translation:" + hashlib.md5(text[:2000].encode()).hexdigest()
                    try:
                        cached = await redis_client.get_cache(cache_key)
                        if cached and cached.get("text"):
                            item["full_translation"] = cached["text"]
                            logger.info(f"Full translation cache hit: {item.get('title', '')[:40]}")
                        else:
                            logger.info(f"Generating full translation: {item.get('title', '')[:40]}")
                            result_t = await ai_svc.generate_full_transcription_translation(text)
                            if result_t.get("success"):
                                item["full_translation"] = result_t["content"]
                                await redis_client.set_cache(cache_key, {"text": result_t["content"]}, 30 * 24 * 3600)
                    except Exception as e:
                        logger.warning(f"Full translation failed: {e}")

            display_list = []
            for i, item in enumerate(items):
                title = item.get("title", "")
                if len(title) > 80:
                    title = title[:80] + "..."
                author = item.get("author", "")
                if author:
                    display_list.append(f"{i+1}. {title} ({author})")
                else:
                    display_list.append(f"{i+1}. {title}")
            return {
                "success": True,
                "needs_notification": True,
                "data": {
                    "source": source_name,
                    "total": len(items),
                    "items": items,
                    "summary": "\n".join(display_list),
                    "folo_view": folo_view,
                    "folo_view_category": view_category,
                    "folo_cursor": cursor,
                    "folo_next_cursor": next_cursor,
                }
            }
        return {
            "success": False,
            "needs_notification": False,
            "error": result.get("error", "抓取失败"),
        }

    async def _process_rss_subscription(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """处理通用 RSS 订阅（自部署 RSSHub / 任意 RSS/Atom 源）。

        config: feed_url（完整地址）或 rsshub_route（自动拼 RSSHUB_BASE_URL），
        rss_limit（每轮最多条目，默认 settings.RSS_DEFAULT_LIMIT）。
        轮询去重：Redis 记录已见条目 id，无新内容时 needs_notification=False。
        """
        subscription_id = data.get("id", "")
        config = data.get("config", {})
        feed_url = resolve_rss_feed_url(config)
        if not feed_url:
            return {
                "success": False,
                "needs_notification": False,
                "error": "RSS 订阅缺少 feed 地址：请在 config 配置 feed_url（完整地址）或 rsshub_route（如 v2ex/topics/latest）",
            }
        try:
            limit = int(config.get("rss_limit") or settings.RSS_DEFAULT_LIMIT)
        except (ValueError, TypeError):
            limit = settings.RSS_DEFAULT_LIMIT
        limit = max(1, min(limit, 50))

        result = await fetch_rss_feed(feed_url, limit=limit)
        if not result.get("success"):
            return {
                "success": False,
                "needs_notification": False,
                "error": result.get("error", "RSS 抓取失败"),
            }

        items = result.get("items", [])
        source_name = data.get("name") or result.get("feed_title") or "RSS 订阅"

        # 去重：只保留本轮新条目（首轮全量推送作为初始回填）
        seen_key = f"subscription:{subscription_id}:rss_seen"
        seen_ids: set = set()
        try:
            cached = await redis_client.get_cache(seen_key)
            if cached and cached.get("ids"):
                seen_ids = set(cached["ids"])
        except Exception as e:
            logger.warning(f"RSS 去重缓存读取失败: {e}")
        new_items = [it for it in items if it.get("id") and it["id"] not in seen_ids]
        new_items = deduplicate_items_by_url(new_items)

        # 可选全文抽取（Trafilatura 带进程锁 + 内置 HTMLParser 兜底）
        if new_items and config.get("extract_full_text"):
            from app.services.extractors import extract_article_text

            sem = asyncio.Semaphore(3)

            async def _extract_one(it: Dict[str, Any]) -> None:
                article_url = it.get("url") or it.get("link") or ""
                if not article_url:
                    return
                async with sem:
                    full_text = await extract_article_text(article_url)
                if full_text and len(full_text) > len(str(it.get("summary") or "")):
                    it["content"] = full_text
                    if len(str(it.get("summary") or "")) < 100:
                        it["summary"] = full_text[:800]

            await asyncio.gather(*[_extract_one(it) for it in new_items])

        try:
            fresh_ids = [it["id"] for it in items if it.get("id")]
            merged = (fresh_ids + [i for i in seen_ids if i not in fresh_ids])[:200]
            await redis_client.set_cache(seen_key, {"ids": merged}, 30 * 24 * 3600)
        except Exception as e:
            logger.warning(f"RSS 去重缓存写入失败: {e}")

        if not new_items:
            return {
                "success": True,
                "needs_notification": False,
                "data": {
                    "source": source_name,
                    "total": 0,
                    "items": [],
                    "summary": "暂无新内容",
                    "feed_url": feed_url,
                },
            }

        display_list = []
        for i, item in enumerate(new_items):
            title = item.get("title", "") or "(无标题)"
            if len(title) > 80:
                title = title[:80] + "..."
            author = item.get("author", "")
            if author:
                display_list.append(f"{i+1}. {title} ({author})")
            else:
                display_list.append(f"{i+1}. {title}")
        return {
            "success": True,
            "needs_notification": True,
            "data": {
                "source": source_name,
                "total": len(new_items),
                "items": new_items,
                "summary": "\n".join(display_list),
                "feed_url": feed_url,
                "feed_title": result.get("feed_title", ""),
            },
        }

    async def _process_lingowhale_daily(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """处理语鲸每日专属日报订阅"""
        config = data.get("config", {})
        user_id = config.get("lingowhale_user_id") or None
        requested_limit = int(config.get("lingowhale_limit") or 0)
        include_detail = bool(config.get("include_detail", True))
        max_pages = int(config.get("lingowhale_max_pages") or (1 if requested_limit > 0 else 50))
        # 未显式指定 lingowhale_detail_max 时按 lingowhale_limit 限流，避免一次性打爆 daily/get 触发 429
        detail_max = int(config.get("lingowhale_detail_max") or 0)
        if detail_max == 0 and requested_limit > 0:
            detail_max = max(requested_limit + 2, 3) if config.get("dedup_seen") else requested_limit
        page_size = int(config.get("lingowhale_page_size") or 20)
        per_item_title_max = int(config.get("lingowhale_item_title_max") or 80)
        per_item_content_max = int(config.get("lingowhale_item_content_max") or 200)
        per_item_summary_max = int(config.get("lingowhale_item_summary_max") or 200)
        use_ai = bool(config.get("lingowhale_use_ai", True))

        all_result = await fetch_lingowhale_daily_all(
            user_id=user_id,
            page_size=page_size,
            max_pages=max_pages,
            include_detail=include_detail,
            detail_max_pages=detail_max,
        )
        if not all_result.get("success"):
            return {
                "success": False,
                "needs_notification": False,
                "error": all_result.get("error") or "语鲸列表抓取失败",
            }

        items = all_result.get("items", [])
        subscription_id = data.get("id", "")
        if config.get("dedup_seen") and subscription_id and items:
            items = await filter_unseen_items(
                subscription_id,
                items,
                key_suffix="lingowhale_seen",
                id_extractor=lambda it: str(it.get("daily_id") or it.get("title") or ""),
                ttl_seconds=30 * 24 * 3600,
            )
            if not items:
                return {
                    "success": True,
                    "needs_notification": False,
                    "data": {
                        "source": data.get("name", "语鲸每日日报"),
                        "total": 0,
                        "items": [],
                        "summary": "暂无新日报",
                    },
                }
        if requested_limit and requested_limit > 0:
            items = items[:requested_limit]

        # 默认拉取语鲸单篇文章全文与真实原文链接（语鲸移动端网页体验差，全文直接进 Telegraph）
        fetch_full_text = bool(config.get("lingowhale_fetch_full_text", True))
        if fetch_full_text and include_detail and items:
            max_full_entries = int(config.get("lingowhale_fulltext_max") or 40)
            await enrich_lingowhale_items_fulltext(items, max_entries=max_full_entries)

        # AI 路径需要更多内容来准确分类，放宽截断限制
        item_content_max = 500 if use_ai else per_item_content_max

        for entry in items:
            title = entry.get("title", "")
            if len(title) > per_item_title_max:
                entry["title"] = title[:per_item_title_max] + "..."
            summary = entry.get("summary", "")
            if len(summary) > per_item_summary_max:
                entry["summary"] = summary[:per_item_summary_max] + "..."
            for grp in entry.get("theme_groups") or []:
                for e in grp.get("entries") or []:
                    t = e.get("title", "")
                    if len(t) > per_item_title_max:
                        e["title"] = t[:per_item_title_max] + "..."
                    c = e.get("content", "")
                    if len(c) > item_content_max:
                        e["content"] = c[:item_content_max] + "..."

        source_name = data.get("name", "语鲸每日日报")
        result_data: Dict[str, Any] = {
            "source": source_name,
            "total": len(items),
            "items": items,
            "lingowhale_pages_fetched": all_result.get("pages_fetched", 0),
            "lingowhale_has_more": all_result.get("has_more", False),
            "lingowhale_subscribe_count": all_result.get("subscribe_count", 0),
        }

        if not use_ai:
            rendered = render_lingowhale_categorized_text(items)
            result_data["summary"] = rendered
            result_data["ai_summary"] = rendered
            result_data["skip_ai"] = True

        return {
            "success": True,
            "needs_notification": True,
            "data": result_data,
        }

    async def _process_weather_subscription(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """处理天气订阅"""
        await asyncio.sleep(1)
        return {
            "success": True,
            "needs_notification": True,
            "data": {
                "message": "天气订阅处理完成",
                "weather": "晴"
            }
        }
    
    async def _process_stock_subscription(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """处理股票订阅"""
        await asyncio.sleep(1)
        return {
            "success": True,
            "needs_notification": True,
            "data": {
                "message": "股票订阅处理完成",
                "stocks": []
            }
        }
    
    async def _process_reminder_subscription(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """处理提醒订阅"""
        reminder_msg = data.get("config", {}).get("message", "提醒事项")
        return {
            "success": True,
            "needs_notification": True,
            "data": {
                "source": "⏰ 提醒",
                "total": 1,
                "items": [{"title": reminder_msg, "summary": "", "image": ""}],
                "summary": reminder_msg,
                "reminder_message": reminder_msg,
            }
        }
    
    async def _process_monitoring_subscription(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """处理监控订阅"""
        await asyncio.sleep(1)
        return {
            "success": True,
            "needs_notification": True,
            "data": {
                "message": "监控订阅处理完成",
                "status": "normal"
            }
        }
    
    async def _process_custom_subscription(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """处理自定义订阅"""
        await asyncio.sleep(1)
        return {
            "success": True,
            "needs_notification": True,
            "data": {
                "message": "自定义订阅处理完成"
            }
        }