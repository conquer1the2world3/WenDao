import asyncio
import hashlib
import logging
from typing import Dict, Any

from app.core.redis_client import redis_client
from app.core.config import settings
from app.models.subscription import (
    Subscription,
    SubscriptionStatus,
    SubscriptionTrack,
    classify_subscription_track,
    get_subscription_pool_id,
)
from app.services.content_fetcher import (
    ContentFetcher,
    enrich_lingowhale_items_fulltext,
    fetch_lingowhale_daily,
    fetch_lingowhale_daily_all,
    fetch_lingowhale_daily_detail,
    fetch_rss_feed,
    flatten_lingowhale_dailies_to_items,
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
            elif subscription_type == "digest_pool":
                result = await self._process_digest_pool(subscription_data)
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

    async def collect_source_items_for_pool(self, member_sub: Dict[str, Any]) -> Dict[str, Any]:
        """从单个图文资讯订阅中采集并标准化条目（不单独触发评分/通知），供综合资讯池聚合去重。"""
        sub_id = str(member_sub.get("id") or "")
        sub_name = str(member_sub.get("name") or "未命名数据源")
        raw_type = str(member_sub.get("type") or "").strip().lower()
        cfg = member_sub.get("config") or {}

        track = classify_subscription_track(raw_type, cfg)
        if track != SubscriptionTrack.POOL_SOURCE:
            return {
                "success": True,
                "items": [],
                "folo_entries": [],
                "skipped": f"非图文资讯池赛道 ({track.value})",
            }

        items: list = []
        folo_entries: list = []
        canonical_type = raw_type

        if raw_type == "lingowhale" or (raw_type == "news" and cfg.get("source") == "lingowhale_daily"):
            canonical_type = "lingowhale"
            user_id = cfg.get("lingowhale_user_id") or None
            requested_limit = int(cfg.get("lingowhale_limit") or 1)
            include_detail = bool(cfg.get("include_detail", True))
            max_pages = int(cfg.get("lingowhale_max_pages") or (1 if requested_limit > 0 else 10))
            detail_max = int(cfg.get("lingowhale_detail_max") or max(requested_limit, 1))
            page_size = int(cfg.get("lingowhale_page_size") or 20)
            all_res = await fetch_lingowhale_daily_all(
                user_id=user_id,
                page_size=page_size,
                max_pages=max_pages,
                include_detail=include_detail,
                detail_max_pages=detail_max,
            )
            if not all_res.get("success"):
                return {"success": False, "items": [], "folo_entries": [], "error": all_res.get("error") or "语鲸抓取失败"}
            dailies = all_res.get("items") or []
            if requested_limit > 0:
                dailies = dailies[:requested_limit]
            if bool(cfg.get("lingowhale_fetch_full_text", True)) and include_detail and dailies:
                max_full = int(cfg.get("lingowhale_fulltext_max") or 40)
                await enrich_lingowhale_items_fulltext(dailies, max_entries=max_full)
            items = flatten_lingowhale_dailies_to_items(dailies, source_name=sub_name)

        elif raw_type == "news":
            canonical_type = "zhihu"
            cap = int(cfg.get("pool_fetch_limit") or cfg.get("max_items") or 20)
            res = await self.content_fetcher.fetch_zhihu_hotlist(limit=cap)
            if not res.get("success"):
                return {"success": False, "items": [], "folo_entries": [], "error": res.get("error") or "知乎热榜抓取失败"}
            items = list(res.get("items") or [])[:cap]

        elif raw_type == "rss":
            feed_url = resolve_rss_feed_url(cfg)
            if not feed_url:
                return {"success": False, "items": [], "folo_entries": [], "error": "RSS 缺少 feed_url/rsshub_route"}
            try:
                limit = int(cfg.get("rss_limit") or settings.RSS_DEFAULT_LIMIT)
            except (ValueError, TypeError):
                limit = settings.RSS_DEFAULT_LIMIT
            limit = max(1, min(limit, 50))
            res = await fetch_rss_feed(feed_url, limit=limit)
            if not res.get("success"):
                return {"success": False, "items": [], "folo_entries": [], "error": res.get("error") or "RSS 抓取失败"}
            items = list(res.get("items") or [])
            if items and cfg.get("extract_full_text"):
                from app.services.extractors import extract_article_text
                sem = asyncio.Semaphore(3)

                async def _ext(it: Dict[str, Any]) -> None:
                    u = it.get("url") or it.get("link") or ""
                    if not u:
                        return
                    async with sem:
                        txt = await extract_article_text(u)
                    if txt and len(txt) > len(str(it.get("summary") or "")):
                        it["content"] = txt
                        if len(str(it.get("summary") or "")) < 100:
                            it["summary"] = txt[:800]

                await asyncio.gather(*[_ext(it) for it in items])

        elif raw_type == "folo":
            token = cfg.get("folo_token") or None
            folo_view = normalize_folo_view(cfg.get("folo_view"))
            view_cat = self.FOLO_VIEW_CATEGORY.get(folo_view, "default")
            folo_limit = cfg.get("folo_limit")
            try:
                limit = int(folo_limit) if folo_limit is not None else (5 if view_cat == "article" else 30)
            except (ValueError, TypeError):
                limit = 5 if view_cat == "article" else 30
            res = await self.content_fetcher.fetch_folo_timeline(
                token=token, limit=limit, view=folo_view, unread_only=True, required_unread=limit,
            )
            if not res.get("success"):
                return {"success": False, "items": [], "folo_entries": [], "error": res.get("error") or "Folo 抓取失败"}
            items = list(res.get("items") or [])
            for it in items:
                eid = it.get("entry_id")
                if eid:
                    folo_entries.append({
                        "entry_id": eid,
                        "title": it.get("title", ""),
                        "folo_token": token or "",
                    })
                if token and not it.get("folo_token"):
                    it["folo_token"] = token

        for it in items:
            it["origin_sub_id"] = sub_id
            it["origin_sub_name"] = sub_name
            it["origin_source_type"] = canonical_type
            if not it.get("feed_title"):
                it["feed_title"] = sub_name
            if not it.get("source_type"):
                it["source_type"] = canonical_type

        return {"success": True, "items": items, "folo_entries": folo_entries, "error": None}

    @staticmethod
    def _pool_item_seen_id(item: Dict[str, Any]) -> str:
        url = normalize_url(str(item.get("url") or item.get("link") or ""))
        if url:
            return f"url:{url}"
        lw_eid = str(item.get("lingowhale_entry_id") or "").strip()
        if lw_eid:
            return f"lw:{lw_eid}"
        eid = str(item.get("entry_id") or "").strip()
        if eid:
            return f"eid:{eid}"
        title = str(item.get("title") or "").strip().lower()
        return f"title:{title}" if title else ""

    async def _process_digest_pool(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """聚合多个图文资讯订阅，执行跨源 URL 去重 + 池级持久去重后交由调度器统一评分与推送。"""
        pool_sub_id = str(data.get("id") or "")
        config = data.get("config") or {}
        pool_id = str(config.get("pool_id") or "default").strip() or "default"
        explicit_ids = [str(s).strip() for s in (config.get("source_ids") or []) if str(s).strip()]
        include_all = bool(config.get("include_all_text_sources", False))

        members: list = []
        if explicit_ids:
            for mid in explicit_ids:
                if mid == pool_sub_id:
                    continue
                sub_raw = await redis_client.get_subscription_data(mid)
                if not sub_raw:
                    continue
                if sub_raw.get("status") in ("paused", "cancelled"):
                    continue
                if classify_subscription_track(sub_raw.get("type"), sub_raw.get("config")) == SubscriptionTrack.POOL_SOURCE:
                    members.append(sub_raw)
        else:
            all_ids = await redis_client.get_all_subscription_ids()
            for mid in all_ids:
                if mid == pool_sub_id:
                    continue
                sub_raw = await redis_client.get_subscription_data(mid)
                if not sub_raw:
                    continue
                if sub_raw.get("status") in ("paused", "cancelled"):
                    continue
                if classify_subscription_track(sub_raw.get("type"), sub_raw.get("config")) != SubscriptionTrack.POOL_SOURCE:
                    continue
                m_pool = get_subscription_pool_id(sub_raw)
                if m_pool == pool_id or (include_all and (sub_raw.get("config") or {}).get("pool_role") != "standalone"):
                    members.append(sub_raw)

        source_name = data.get("name") or "每日综合资讯池"
        if not members:
            return {
                "success": True,
                "needs_notification": False,
                "data": {
                    "source": source_name,
                    "source_type": "digest_pool",
                    "pool_id": pool_id,
                    "total": 0,
                    "items": [],
                    "summary": "资讯池暂无启用中的图文数据源",
                },
            }

        sem = asyncio.Semaphore(3)

        async def _collect_one(m: Dict[str, Any]):
            async with sem:
                return m, await self.collect_source_items_for_pool(m)

        results = await asyncio.gather(*[_collect_one(m) for m in members], return_exceptions=True)

        raw_items: list = []
        all_folo_entries: list = []
        source_stats: Dict[str, int] = {}
        source_errors: list = []

        for res in results:
            if isinstance(res, Exception):
                source_errors.append(str(res))
                continue
            member_sub, collected = res
            m_name = str(member_sub.get("name") or member_sub.get("id"))
            if not collected.get("success"):
                err = collected.get("error") or "未知错误"
                logger.warning(f"资讯池采集子源 {m_name} 失败: {err}")
                source_errors.append(f"{m_name}: {err}")
                continue
            c_items = collected.get("items") or []
            source_stats[m_name] = len(c_items)
            raw_items.extend(c_items)
            all_folo_entries.extend(collected.get("folo_entries") or [])

        if not raw_items and source_errors:
            return {
                "success": False,
                "needs_notification": False,
                "error": f"资讯池全部数据源采集失败: {'; '.join(source_errors[:3])}",
            }

        url_deduped = deduplicate_items_by_url(raw_items)
        url_merged_count = len(raw_items) - len(url_deduped)
        items = url_deduped

        if config.get("dedup_seen", True) and pool_sub_id and items:
            items = await filter_unseen_items(
                pool_sub_id,
                items,
                key_suffix="pool_seen",
                id_extractor=self._pool_item_seen_id,
                ttl_seconds=30 * 24 * 3600,
                max_seen=1000,
            )

        logger.info(
            f"资讯池 [{source_name}] 采集完成: {len(members)} 个数据源 -> "
            f"原始 {len(raw_items)} 条 -> 跨源URL去重 -{url_merged_count} -> "
            f"池级未读过滤后 {len(items)} 条"
        )

        if not items:
            return {
                "success": True,
                "needs_notification": False,
                "data": {
                    "source": source_name,
                    "source_type": "digest_pool",
                    "pool_id": pool_id,
                    "total": 0,
                    "items": [],
                    "all_folo_entries": all_folo_entries,
                    "source_stats": source_stats,
                    "source_errors": source_errors,
                    "summary": "暂无新资讯",
                },
            }

        display_list = []
        for i, it in enumerate(items[:30]):
            title = str(it.get("title") or "").strip()[:80]
            src_lbl = str(it.get("origin_sub_name") or it.get("feed_title") or "").strip()
            display_list.append(f"{i+1}. [{src_lbl}] {title}" if src_lbl else f"{i+1}. {title}")

        return {
            "success": True,
            "needs_notification": True,
            "data": {
                "source": source_name,
                "source_type": "digest_pool",
                "pool_id": pool_id,
                "total": len(items),
                "items": items,
                "all_folo_entries": all_folo_entries,
                "source_stats": source_stats,
                "source_errors": source_errors,
                "url_merged_count": url_merged_count,
                "summary": "\n".join(display_list),
            },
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