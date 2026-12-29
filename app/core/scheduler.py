import asyncio
import logging
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger
from datetime import datetime
from typing import List, Dict, Any

from app.core.config import settings
from app.core.redis_client import redis_client
from app.core.run_store import run_store
from app.models.subscription import get_subscription_pool_id
from app.services.subscription_service import SubscriptionService
from app.services.content_fetcher import mark_folo_read
from app.services.notification_service import NotificationService, _build_failure_message_text, strip_content_html
from app.services.ai_service import AIService
from app.services.dedup_service import (
    apply_balanced_digest,
    deduplicate_items_by_topic,
    filter_and_rank_items,
)
from app.services.email_service import email_service
from app.services.profile_registry import profile_registry
from app.services.rag_service import rag_service

logger = logging.getLogger(__name__)

class Scheduler:
    """任务调度器"""
    
    def __init__(self):
        self.scheduler = AsyncIOScheduler()
        self.subscription_service = SubscriptionService()
        self.notification_service = NotificationService()
        self.ai_service = AIService()
        self.is_running = False
        self._last_lingowhale_warning_at: float = 0.0
        
    def start(self):
        """启动调度器"""
        if self.is_running:
            logger.warning("调度器已在运行中")
            return
        
        # 添加订阅检查任务
        self.scheduler.add_job(
            self.check_subscriptions,
            IntervalTrigger(minutes=settings.SCHEDULER_INTERVAL_MINUTES),
            id="check_subscriptions",
            name="检查订阅状态",
            replace_existing=True
        )
        
        # 添加通知发送任务
        self.scheduler.add_job(
            self.send_notifications,
            IntervalTrigger(minutes=settings.SCHEDULER_INTERVAL_MINUTES),
            id="send_notifications",
            name="发送通知",
            replace_existing=True
        )
        
        # 添加队列监控任务
        self.scheduler.add_job(
            self.monitor_queues,
            IntervalTrigger(minutes=5),
            id="monitor_queues",
            name="监控队列状态",
            replace_existing=True
        )
        
        # 添加定时触发检查任务
        self.scheduler.add_job(
            self.check_cron_triggers,
            IntervalTrigger(minutes=1),
            id="check_cron_triggers",
            name="检查定时触发",
            replace_existing=True
        )

        # 添加语鲸 token 检查与自动续期任务（每 6 小时检查一次，临期自动刷新）
        self.scheduler.add_job(
            self.check_lingowhale_token,
            IntervalTrigger(hours=6),
            id="check_lingowhale_token",
            name="检查并自动续期语鲸Token",
            replace_existing=True
        )

        # 可选：IMAP 邮件订阅/退订自动同步任务
        if settings.EMAIL_IMAP_ENABLED and settings.EMAIL_IMAP_HOST:
            self.scheduler.add_job(
                self.check_email_subscriptions,
                IntervalTrigger(minutes=5),
                id="check_email_subscriptions",
                name="同步邮件订阅者",
                replace_existing=True
            )

        self.scheduler.start()
        self.is_running = True
        logger.info("任务调度器已启动")
        
        # 立即执行一次订阅检查与语鲸 token 检查（启动即自动续期已过期但可刷新的 token）
        asyncio.create_task(self.check_lingowhale_token())
        asyncio.create_task(self.check_subscriptions())
        
    def shutdown(self):
        """关闭调度器"""
        if self.scheduler.running:
            self.scheduler.shutdown()
            self.is_running = False
            logger.info("任务调度器已关闭")
    
    async def check_subscriptions(self):
        """检查订阅状态（使用 LMOVE 可靠出队 + 有界并发，避免单条慢任务阻塞全部订阅）"""
        logger.info("开始检查订阅状态...")

        try:
            # 恢复卡在 processing 状态的订阅
            await self._recover_stale_processing()

            # 批量可靠出队，按 SUBSCRIPTION_CONCURRENCY 并发处理
            batch: List[tuple] = []
            while True:
                subscription_data, raw_payload = await redis_client.dequeue_subscription_reliable()
                if not subscription_data:
                    break
                batch.append((subscription_data, raw_payload))

            if batch:
                sem = asyncio.Semaphore(max(1, int(settings.SUBSCRIPTION_CONCURRENCY or 2)))

                async def _run_item(sub_data: Dict[str, Any], raw: Any) -> None:
                    try:
                        async with sem:
                            await self.process_subscription(sub_data)
                    finally:
                        if raw:
                            await redis_client.ack_subscription(raw)

                await asyncio.gather(*[_run_item(s, r) for s, r in batch])

            logger.info("订阅状态检查完成")

        except asyncio.CancelledError:
            logger.error("检查订阅状态任务被取消")
        except Exception as e:
            logger.error(f"检查订阅状态时发生错误: {e}")

    async def _recover_stale_processing(self):
        """恢复卡在 processing 状态的订阅（超过10分钟无进展视为卡住）"""
        try:
            ids = await redis_client.get_all_subscription_ids()
            now = datetime.now()
            recovered = 0
            for sub_id in ids:
                status_data = await redis_client.get_subscription_status(sub_id)
                if not status_data or status_data.get("status") != "processing":
                    continue
                updated_at = status_data.get("updated_at")
                if not updated_at:
                    continue
                try:
                    updated_dt = datetime.fromisoformat(updated_at)
                except (ValueError, TypeError):
                    continue
                if (now - updated_dt).total_seconds() < 600:  # 10分钟
                    continue
                logger.warning(f"检测到卡住的订阅: {sub_id}, 最后更新: {updated_at}")
                await redis_client.set_subscription_status(
                    sub_id, "failed",
                    {"error": "处理超时", "reason": "stale_processing"}
                )
                # 入队失败通知
                sub_data = await redis_client.get_subscription_data(sub_id)
                if sub_data:
                    failure_text = _build_failure_message_text(
                        source=sub_data.get("name", "未知订阅"),
                        sub_type=sub_data.get("type", "未知"),
                        failure_reason="stale_processing",
                        error_detail="处理超时(卡住恢复)",
                        retry_count=await redis_client.get_retry_count(sub_id),
                    )
                    await redis_client.enqueue_notification({
                        "subscription_id": sub_id,
                        "type": "telegram",
                        "subscription_type": sub_data.get("type"),
                        "ai_style": sub_data.get("ai_style", "normal"),
                        "data": {
                            "source": sub_data.get("name", "未知订阅"),
                            "total": 0,
                            "items": [],
                            "summary": "",
                            "ai_summary": failure_text,
                            "skip_ai": True,
                            "is_failure_notification": True,
                        },
                        "timestamp": datetime.now().isoformat()
                    })
                recovered += 1
            if recovered:
                logger.info(f"已恢复 {recovered} 个卡住的订阅")
        except Exception as e:
            logger.error(f"恢复卡住订阅时出错: {e}")
    
    async def process_subscription(self, subscription_data: Dict[str, Any]):
        """处理单个订阅"""
        subscription_id = subscription_data.get("id")
        if not subscription_id:
            logger.error("订阅数据缺少ID")
            return
        
        try:
            logger.info(f"处理订阅: {subscription_id}")
            
            # 检查重试次数
            retry_count = await redis_client.get_retry_count(subscription_id)
            if retry_count >= settings.MAX_RETRY_COUNT:
                logger.warning(f"订阅 {subscription_id} 已达到最大重试次数，标记为失败")
                await redis_client.set_subscription_status(
                    subscription_id,
                    "failed",
                    {"reason": "max_retries_exceeded", "retry_count": retry_count}
                )
                return
            
            # 调用订阅服务处理
            result = await self.subscription_service.process_subscription(subscription_data)
            
            if result.get("success"):
                # 处理成功，清除重试计数
                await redis_client.clear_retry_count(subscription_id)
                status_data = result.get("data", {})
                if status_data.get("items"):
                    status_data = {**status_data, "items": strip_content_html(status_data["items"])}
                await redis_client.set_subscription_status(
                    subscription_id,
                    "completed",
                    {"result": status_data}
                )
                
                # 如果需要发送通知，执行可选 Profile/评分/主题去重/配额/块级富化 → 生成摘要并加入通知队列
                if result.get("needs_notification"):
                    notification_payload = result.get("data", {})
                    sub_config = subscription_data.get("config") or {}
                    sub_type = subscription_data.get("type")
                    folo_view_cat = notification_payload.get("folo_view_category")
                    is_audio_folo = folo_view_cat == "audio"
                    run_id = run_store.new_run_id(subscription_id)

                    # 解析声明式 Profile（显式 config.profile > 类型默认映射）
                    profile = profile_registry.resolve_for_subscription(
                        sub_type or "", sub_config, folo_view_category=folo_view_cat
                    )

                    # Pass-1 评分筛选、主题去重、分类配额与 Pass-2 块级富化（按订阅 config 按需开启）
                    score_threshold_raw = sub_config.get("score_threshold")
                    score_threshold = float(score_threshold_raw) if score_threshold_raw is not None else None
                    max_items_raw = sub_config.get("max_items")
                    max_items = int(max_items_raw) if max_items_raw else None
                    category_limits = sub_config.get("category_limits")
                    default_cat_limit = sub_config.get("default_category_limit")
                    source_limits = sub_config.get("source_limits")
                    default_source_limit = sub_config.get("default_source_limit")
                    enable_scoring = bool(sub_config.get("enable_scoring", False)) or (score_threshold is not None)
                    enable_topic_dedup = bool(sub_config.get("topic_dedup", False))
                    enable_enrichment = bool(sub_config.get("enable_enrichment", False))
                    scorable_types = {"news", "rss", "folo", "lingowhale", "digest_pool"}
                    payload_items = notification_payload.get("items") or []

                    if payload_items:
                        await run_store.save_stage(
                            run_id, subscription_id, "raw", payload_items,
                            stage_meta={"count": len(payload_items), "profile": profile.id if profile else None},
                        )

                    if (
                        sub_type in scorable_types
                        and not is_audio_folo
                        and not notification_payload.get("skip_ai")
                        and payload_items
                    ):
                        working_items = list(payload_items)
                        raw_total_count = len(working_items)
                        if sub_type == "folo":
                            all_folo_entries = [
                                {"entry_id": it.get("entry_id"), "title": it.get("title", ""), "folo_token": it.get("folo_token") or sub_config.get("folo_token") or ""}
                                for it in working_items
                                if it.get("entry_id")
                            ]
                        elif sub_type == "digest_pool":
                            all_folo_entries = list(notification_payload.get("all_folo_entries") or [])
                        else:
                            all_folo_entries = []

                        def _item_identity(it: Dict[str, Any]) -> str:
                            return str(
                                it.get("entry_id")
                                or it.get("lingowhale_entry_id")
                                or it.get("url")
                                or it.get("link")
                                or it.get("title")
                                or ""
                            )

                        def _compact_passed(items_pool: List[Dict[str, Any]], selected_list: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
                            selected_ids = {_item_identity(it) for it in selected_list}
                            dropped = [it for it in items_pool if _item_identity(it) not in selected_ids]
                            dropped.sort(
                                key=lambda x: -(float(x["ai_score"]) if x.get("ai_score") is not None else -1.0)
                            )
                            compact: List[Dict[str, Any]] = []
                            for it in dropped:
                                compact.append({
                                    "entry_id": it.get("entry_id", ""),
                                    "title": it.get("title", ""),
                                    "url": it.get("url") or it.get("link", ""),
                                    "author": it.get("author", ""),
                                    "feed_title": it.get("feed_title", ""),
                                    "origin_sub_name": it.get("origin_sub_name", ""),
                                    "merged_sources": list(it.get("merged_sources") or []),
                                    "ai_score": it.get("ai_score"),
                                    "ai_reason": it.get("ai_reason", ""),
                                    "ai_item_summary": it.get("ai_item_summary", ""),
                                    "ai_tags": list(it.get("ai_tags") or []),
                                    "summary": str(it.get("summary") or "")[:200],
                                })
                            return compact

                        if enable_scoring:
                            source_label = notification_payload.get("source") or subscription_data.get("name", "")
                            rubric = sub_config.get("scoring_rubric") or ""
                            scored_all = await self.ai_service.analyze_items(
                                working_items,
                                source_name=source_label,
                                rubric=rubric,
                                profile=profile,
                            )
                            await run_store.save_stage(
                                run_id, subscription_id, "scored", scored_all,
                                stage_meta={"count": len(scored_all)},
                            )
                            working_items, stats = filter_and_rank_items(
                                scored_all,
                                score_threshold=score_threshold,
                                max_items=None,  # 先做主题去重与配额均衡再统一截断
                            )
                            if enable_topic_dedup and len(working_items) >= 3:
                                working_items = await deduplicate_items_by_topic(
                                    working_items, self.ai_service
                                )
                            working_items = apply_balanced_digest(
                                working_items,
                                max_items=max_items,
                                category_limits=category_limits if isinstance(category_limits, dict) else None,
                                default_category_limit=int(default_cat_limit) if default_cat_limit else None,
                                source_limits=source_limits if isinstance(source_limits, dict) else None,
                                default_source_limit=int(default_source_limit) if default_source_limit else None,
                            )
                            passed_items = _compact_passed(scored_all, working_items)
                            await run_store.save_stage(
                                run_id, subscription_id, "filtered", working_items,
                                stage_meta={
                                    "raw_total": raw_total_count,
                                    "selected": len(working_items),
                                    "passed": len(passed_items),
                                    "threshold": score_threshold,
                                },
                            )
                            notification_payload["items"] = working_items
                            notification_payload["passed_items"] = passed_items
                            if all_folo_entries:
                                notification_payload["all_folo_entries"] = all_folo_entries
                            notification_payload["total"] = len(working_items)
                            notification_payload["raw_total"] = raw_total_count
                            notification_payload["filtered_out"] = raw_total_count - len(working_items)
                            logger.info(
                                f"Pass-1 评分筛选完成 {subscription_id}: "
                                f"{raw_total_count} -> {len(working_items)} 条 (未入选 {len(passed_items)} 条, "
                                f"threshold={score_threshold}, max_items={max_items}, topic_dedup={enable_topic_dedup})"
                            )
                            if not working_items and not sub_config.get("notify_when_filtered_empty"):
                                # Folo / 综合资讯池中的 Folo 订阅全部未达标时默认仍标记已读，避免下轮重复拉取与重复评分死循环
                                if (
                                    sub_type in ("folo", "digest_pool")
                                    and all_folo_entries
                                    and bool(sub_config.get("folo_mark_passed_read", True))
                                ):
                                    by_token: Dict[str, List[str]] = {}
                                    for e in all_folo_entries:
                                        eid = e.get("entry_id")
                                        if not eid:
                                            continue
                                        tok = e.get("folo_token") or sub_config.get("folo_token") or ""
                                        by_token.setdefault(tok, []).append(eid)
                                    for tok, eids in by_token.items():
                                        asyncio.ensure_future(mark_folo_read(eids, token=tok or None))
                                    if by_token:
                                        logger.info(
                                            f"订阅 {subscription_id} 全部 {sum(len(v) for v in by_token.values())} 条 Folo 内容未达阈值，已自动标记已读避免重复评分"
                                        )
                                logger.info(f"订阅 {subscription_id} 所有条目均未达到评分阈值，跳过本次推送")
                                return
                        else:
                            original_pool = list(working_items)
                            if enable_topic_dedup and len(working_items) >= 3:
                                working_items = await deduplicate_items_by_topic(
                                    working_items, self.ai_service
                                )
                            if (
                                category_limits
                                or default_cat_limit
                                or source_limits
                                or default_source_limit
                                or (max_items and len(working_items) > max_items)
                            ):
                                working_items = apply_balanced_digest(
                                    working_items,
                                    max_items=max_items,
                                    category_limits=category_limits if isinstance(category_limits, dict) else None,
                                    default_category_limit=int(default_cat_limit) if default_cat_limit else None,
                                    source_limits=source_limits if isinstance(source_limits, dict) else None,
                                    default_source_limit=int(default_source_limit) if default_source_limit else None,
                                )
                            if len(working_items) != raw_total_count:
                                passed_items = _compact_passed(original_pool, working_items)
                                notification_payload["raw_total"] = raw_total_count
                                notification_payload["items"] = working_items
                                notification_payload["passed_items"] = passed_items
                                if all_folo_entries:
                                    notification_payload["all_folo_entries"] = all_folo_entries
                                notification_payload["total"] = len(working_items)
                                notification_payload["filtered_out"] = raw_total_count - len(working_items)
                                await run_store.save_stage(
                                    run_id, subscription_id, "filtered", working_items,
                                    stage_meta={"raw_total": raw_total_count, "selected": len(working_items)},
                                )

                        # Pass-2 块级隔离富化（仅对 Top N 高分条目，接入 RAG history_search）
                        if enable_enrichment and profile is not None and notification_payload.get("items"):
                            enrich_top_n = int(sub_config.get("enrich_top_n") or 5)
                            enriched_items = await self.ai_service.enrich_items(
                                notification_payload["items"],
                                profile,
                                top_n=enrich_top_n,
                                history_tool=rag_service.search_for_enrichment,
                            )
                            notification_payload["items"] = enriched_items
                            await run_store.save_stage(
                                run_id, subscription_id, "enriched", enriched_items,
                                stage_meta={"top_n": enrich_top_n, "profile": profile.id},
                            )

                    if sub_type == "reminder":
                        # 提醒类型跳过AI，直接用预设内容
                        notification_payload["ai_summary"] = notification_payload.get("reminder_message", "提醒事项")
                        logger.info(f"提醒订阅跳过AI: {subscription_id}")
                    elif notification_payload.get("skip_ai") and notification_payload.get("ai_summary"):
                        logger.info(f"订阅自带内容，跳过AI: {subscription_id}")
                    else:
                        ai_context = {
                            "type": subscription_data.get("type"),
                            "data": notification_payload,
                            "subscription_name": subscription_data.get("name"),
                            "ai_style": subscription_data.get("ai_style", "normal"),
                            "ai_temperature": subscription_data.get("ai_temperature"),
                            "ai_prompt_template": subscription_data.get("ai_prompt_template"),
                        }
                        if notification_payload.get("folo_view_category") == "audio":
                            items_list = notification_payload.get("items", [])
                            if items_list and items_list[0].get("transcription"):
                                ai_context["transcription"] = items_list[0]["transcription"]
                        try:
                            ai_result = await self.ai_service.generate_notification_content(ai_context)
                            if ai_result.get("success"):
                                notification_payload["ai_summary"] = ai_result["content"]
                                logger.info(f"AI内容生成成功: {subscription_id}")
                        except Exception as e:
                            logger.warning(f"AI内容生成失败 {subscription_id}: {e}")

                    notification_method = subscription_data.get("notification_method")
                    if hasattr(notification_method, "value"):
                        notification_method = notification_method.value
                    webhook_url = subscription_data.get("webhook_url")
                    if not notification_method:
                        notification_type = "telegram"
                    elif notification_method == "webhook" and not (webhook_url or settings.DEFAULT_WEBHOOK_URL):
                        # 兼容旧订阅（未显式传 notification_method 时 schema 默认为 webhook 但未配 URL）
                        notification_type = "telegram"
                    else:
                        notification_type = notification_method

                    notification_data = {
                        "subscription_id": subscription_id,
                        "type": notification_type,
                        "webhook_url": webhook_url,
                        "subscription_type": subscription_data.get("type"),
                        "ai_style": subscription_data.get("ai_style", "normal"),
                        "config": sub_config,
                        "run_id": run_id,
                        "data": notification_payload,
                        "timestamp": datetime.now().isoformat()
                    }
                    await run_store.save_stage(
                        run_id, subscription_id, "rendered",
                        {
                            "source": notification_payload.get("source", ""),
                            "total": notification_payload.get("total", 0),
                            "ai_summary": notification_payload.get("ai_summary", ""),
                            "notification_type": notification_type,
                        },
                    )
                    await redis_client.enqueue_notification(notification_data)
                    
            else:
                # 处理失败，增加重试计数
                new_retry_count = await redis_client.add_retry_count(subscription_id)
                logger.warning(f"订阅 {subscription_id} 处理失败，重试计数: {new_retry_count}")
                
                # 如果还有重试机会，重新加入队列
                if new_retry_count < settings.MAX_RETRY_COUNT:
                    await redis_client.enqueue_subscription(subscription_data)
                    await redis_client.set_subscription_status(
                        subscription_id,
                        "retrying",
                        {"retry_count": new_retry_count, "error": result.get("error")}
                    )
                else:
                    await redis_client.set_subscription_status(
                        subscription_id,
                        "failed",
                        {"reason": "max_retries_exceeded", "retry_count": new_retry_count}
                    )
                    # 入队失败通知
                    failure_text = _build_failure_message_text(
                        source=subscription_data.get("name", "未知订阅"),
                        sub_type=subscription_data.get("type", "未知"),
                        failure_reason="max_retries_exceeded",
                        error_detail=result.get("error", ""),
                        retry_count=new_retry_count,
                    )
                    await redis_client.enqueue_notification({
                        "subscription_id": subscription_id,
                        "type": "telegram",
                        "subscription_type": subscription_data.get("type"),
                        "ai_style": subscription_data.get("ai_style", "normal"),
                        "data": {
                            "source": subscription_data.get("name", "未知订阅"),
                            "total": 0,
                            "items": [],
                            "summary": "",
                            "ai_summary": failure_text,
                            "skip_ai": True,
                            "is_failure_notification": True,
                        },
                        "timestamp": datetime.now().isoformat()
                    })
                    
        except asyncio.CancelledError:
            logger.error(f"处理订阅 {subscription_id} 被取消")
            await redis_client.set_subscription_status(
                subscription_id,
                "failed",
                {"error": "订阅处理被取消", "reason": "cancelled"}
            )
            # 入队失败通知
            failure_text = _build_failure_message_text(
                source=subscription_data.get("name", "未知订阅"),
                sub_type=subscription_data.get("type", "未知"),
                failure_reason="cancelled",
                error_detail="订阅处理被取消",
                retry_count=await redis_client.get_retry_count(subscription_id),
            )
            await redis_client.enqueue_notification({
                "subscription_id": subscription_id,
                "type": "telegram",
                "subscription_type": subscription_data.get("type"),
                "ai_style": subscription_data.get("ai_style", "normal"),
                "data": {
                    "source": subscription_data.get("name", "未知订阅"),
                    "total": 0,
                    "items": [],
                    "summary": "",
                    "ai_summary": failure_text,
                    "skip_ai": True,
                    "is_failure_notification": True,
                },
                "timestamp": datetime.now().isoformat()
            })
        except Exception as e:
            logger.error(f"处理订阅 {subscription_id} 时发生错误: {e}")
            # 增加重试计数
            new_retry_count = await redis_client.add_retry_count(subscription_id)
            if new_retry_count < settings.MAX_RETRY_COUNT:
                await redis_client.enqueue_subscription(subscription_data)
            else:
                # 达到最大重试次数，入队失败通知
                failure_text = _build_failure_message_text(
                    source=subscription_data.get("name", "未知订阅"),
                    sub_type=subscription_data.get("type", "未知"),
                    failure_reason="exception",
                    error_detail=str(e),
                    retry_count=new_retry_count,
                )
                await redis_client.enqueue_notification({
                    "subscription_id": subscription_id,
                    "type": "telegram",
                    "subscription_type": subscription_data.get("type"),
                    "ai_style": subscription_data.get("ai_style", "normal"),
                    "data": {
                        "source": subscription_data.get("name", "未知订阅"),
                        "total": 0,
                        "items": [],
                        "summary": "",
                        "ai_summary": failure_text,
                        "skip_ai": True,
                        "is_failure_notification": True,
                    },
                    "timestamp": datetime.now().isoformat()
                })
    
    async def send_notifications(self):
        """发送通知"""
        try:
            # 从Redis队列获取待发送的通知
            while True:
                notification_data = await redis_client.dequeue_notification()
                if not notification_data:
                    break
                    
                await self.process_notification(notification_data)
                
        except (Exception, asyncio.CancelledError) as e:
            logger.error(f"发送通知时发生错误: {e}")
    
    async def process_notification(self, notification_data: Dict[str, Any]):
        """处理单个通知（支持发送失败自动重试，最多 NOTIFICATION_MAX_RETRIES 次）"""
        subscription_id = notification_data.get("subscription_id")
        notification_type = notification_data.get("type")
        attempt = int(notification_data.get("_notify_attempt", 0))

        try:
            logger.info(f"发送通知: {subscription_id} - {notification_type} (attempt={attempt + 1})")

            # 调用通知服务发送通知
            result = await self.notification_service.send_notification(notification_data)

            if result.get("success"):
                logger.info(f"通知发送成功: {subscription_id}")
            else:
                err = result.get("error")
                logger.error(f"通知发送失败: {subscription_id} - {err}")
                next_attempt = attempt + 1
                if next_attempt < settings.NOTIFICATION_MAX_RETRIES:
                    retry_payload = {**notification_data, "_notify_attempt": next_attempt}
                    await redis_client.enqueue_notification(retry_payload)
                    logger.info(
                        f"通知已重新入队重试 ({next_attempt}/{settings.NOTIFICATION_MAX_RETRIES}): {subscription_id}"
                    )

        except (Exception, asyncio.CancelledError) as e:
            logger.error(f"处理通知 {subscription_id} 时发生错误: {e}")
            next_attempt = attempt + 1
            if not isinstance(e, asyncio.CancelledError) and next_attempt < settings.NOTIFICATION_MAX_RETRIES:
                retry_payload = {**notification_data, "_notify_attempt": next_attempt}
                await redis_client.enqueue_notification(retry_payload)

    async def check_email_subscriptions(self):
        """定期同步 IMAP 邮件订阅/退订指令"""
        try:
            await email_service.sync_imap_subscriptions()
        except Exception as e:
            logger.error(f"同步邮件订阅失败: {e}")
    
    async def monitor_queues(self):
        """监控队列状态"""
        try:
            if not redis_client.redis:
                logger.warning("Redis未连接，无法监控队列")
                return
            
            # 获取队列长度
            subscription_queue_len = await redis_client.redis.llen(settings.REDIS_SUBSCRIPTION_QUEUE)
            notification_queue_len = await redis_client.redis.llen(settings.REDIS_NOTIFICATION_QUEUE)
            
            logger.info(f"队列状态 - 订阅队列: {subscription_queue_len}, 通知队列: {notification_queue_len}")
            
            # 如果队列过长，可以发出警告
            if subscription_queue_len > 100:
                logger.warning(f"订阅队列过长: {subscription_queue_len}")
            if notification_queue_len > 50:
                logger.warning(f"通知队列过长: {notification_queue_len}")
                
        except Exception as e:
            logger.error(f"监控队列时发生错误: {e}")

    async def check_cron_triggers(self):
        """检查 v2.0 Source 抓取与 DigestRule 定时推送触发"""
        try:
            from croniter import croniter
            from sqlalchemy import select
            from app.core.database import get_session_factory
            from app.models.v2 import DigestRule, Source
            from app.services.source_service import fetch_and_ingest_source
            from app.services.digest_service import digest_service

            now = datetime.now()
            factory = get_session_factory()

            # 1. Trigger Source fetch_cron jobs
            async with factory() as session:
                sources = (
                    await session.execute(
                        select(Source).where(
                            Source.enabled.is_(True),
                            Source.fetch_cron.is_not(None),
                        )
                    )
                ).scalars().all()
                due_source_ids = []
                for src in sources:
                    try:
                        if src.fetch_cron and croniter.match(src.fetch_cron, now):
                            due_source_ids.append((src.id, src.name))
                    except (ValueError, KeyError):
                        logger.warning(f"无效的 Source cron: {src.fetch_cron} ({src.name})")

            for src_id, src_name in due_source_ids:
                async def _run_source(sid=src_id, sname=src_name):
                    async with factory() as s:
                        obj = await s.get(Source, sid)
                        if obj and obj.enabled:
                            try:
                                await fetch_and_ingest_source(s, obj)
                            except Exception as exc:
                                logger.error(f"定时抓取 Source 失败 [{sname}]: {exc}")
                asyncio.create_task(_run_source())

            # 2. Trigger DigestRule cron_expression jobs
            async with factory() as session:
                rules = (
                    await session.execute(
                        select(DigestRule).where(
                            DigestRule.enabled.is_(True),
                            DigestRule.cron_expression.is_not(None),
                        )
                    )
                ).scalars().all()
                due_rule_ids = []
                for rule in rules:
                    try:
                        if rule.cron_expression and croniter.match(rule.cron_expression, now):
                            due_rule_ids.append((rule.id, rule.name))
                    except (ValueError, KeyError):
                        logger.warning(f"无效的 DigestRule cron: {rule.cron_expression} ({rule.name})")

            for rule_id, rule_name in due_rule_ids:
                async def _run_rule(rid=rule_id, rname=rule_name):
                    async with factory() as s:
                        obj = await s.get(DigestRule, rid)
                        if obj and obj.enabled:
                            try:
                                logger.info(f"定时触发 DigestRule: {rname}")
                                await digest_service.execute_rule(s, obj, fetch_first=True)
                            except Exception as exc:
                                logger.error(f"定时执行 DigestRule 失败 [{rname}]: {exc}")
                asyncio.create_task(_run_rule())

        except Exception as e:
            logger.error(f"检查定时触发时发生错误: {e}")

    async def check_lingowhale_token(self):
        """检查语鲸 token 过期状态：临期/过期且 auth-token 有效时自动续期，无法自动恢复时再发送警告"""
        try:
            import time
            from app.services.content_fetcher import (
                check_lingowhale_token_expiration,
                ensure_lingowhale_tokens_valid,
            )

            refresh_res = await ensure_lingowhale_tokens_valid(persist=True)
            result = check_lingowhale_token_expiration()

            if result["needs_warning"]:
                msg = result["warning_message"]
                if not refresh_res.get("success") and refresh_res.get("error"):
                    msg += f"\n\n自动续期尝试失败：{refresh_res['error']}"
                logger.warning(f"语鲸 token 过期警告: {msg}")
                now = time.time()
                if now - self._last_lingowhale_warning_at >= 23 * 3600:
                    await self.notification_service.send_token_expiration_warning(msg)
                    self._last_lingowhale_warning_at = now
            else:
                self._last_lingowhale_warning_at = 0.0
                at = result["access_token"]
                auth = result["auth_token"]
                days_info = []
                if at["configured"] and at["days_remaining"] is not None:
                    days_info.append(f"access-token: {at['days_remaining']}天")
                if auth["configured"] and auth["days_remaining"] is not None:
                    days_info.append(f"auth-token: {auth['days_remaining']}天")
                if days_info:
                    refreshed_note = " (已自动续期)" if not refresh_res.get("skipped") and refresh_res.get("success") else ""
                    logger.info(f"语鲸 token 状态正常{refreshed_note}: {', '.join(days_info)}")
        except Exception as e:
            logger.error(f"检查语鲸 token 过期时发生错误: {e}")

# 创建全局调度器实例
scheduler = Scheduler()