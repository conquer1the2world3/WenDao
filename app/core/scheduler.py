import asyncio
import logging
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger
from datetime import datetime
from typing import List, Dict, Any

from app.core.config import settings
from app.core.redis_client import redis_client
from app.services.subscription_service import SubscriptionService
from app.services.notification_service import NotificationService, _build_failure_message_text
from app.services.ai_service import AIService

logger = logging.getLogger(__name__)

class Scheduler:
    """任务调度器"""
    
    def __init__(self):
        self.scheduler = AsyncIOScheduler()
        self.subscription_service = SubscriptionService()
        self.notification_service = NotificationService()
        self.ai_service = AIService()
        self.is_running = False
        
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

        # 添加语鲸 token 过期检查任务（每天检查一次）
        self.scheduler.add_job(
            self.check_lingowhale_token,
            IntervalTrigger(hours=24),
            id="check_lingowhale_token",
            name="检查语鲸Token过期",
            replace_existing=True
        )

        self.scheduler.start()
        self.is_running = True
        logger.info("任务调度器已启动")
        
        # 立即执行一次订阅检查
        asyncio.create_task(self.check_subscriptions())
        
    def shutdown(self):
        """关闭调度器"""
        if self.scheduler.running:
            self.scheduler.shutdown()
            self.is_running = False
            logger.info("任务调度器已关闭")
    
    async def check_subscriptions(self):
        """检查订阅状态"""
        logger.info("开始检查订阅状态...")
        
        try:
            # 恢复卡在 processing 状态的订阅
            await self._recover_stale_processing()

            # 从Redis队列获取待处理的订阅
            while True:
                subscription_data = await redis_client.dequeue_subscription()
                if not subscription_data:
                    break
                    
                await self.process_subscription(subscription_data)
                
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
                await redis_client.set_subscription_status(
                    subscription_id,
                    "completed",
                    {"result": result.get("data")}
                )
                
                # 如果需要发送通知，生成AI摘要并加入通知队列
                if result.get("needs_notification"):
                    notification_payload = result.get("data", {})

                    if subscription_data.get("type") == "reminder":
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

                    notification_data = {
                        "subscription_id": subscription_id,
                        "type": "telegram",
                        "subscription_type": subscription_data.get("type"),
                        "ai_style": subscription_data.get("ai_style", "normal"),
                        "data": notification_payload,
                        "timestamp": datetime.now().isoformat()
                    }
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
        """处理单个通知"""
        subscription_id = notification_data.get("subscription_id")
        notification_type = notification_data.get("type")
        
        try:
            logger.info(f"发送通知: {subscription_id} - {notification_type}")
            
            # 调用通知服务发送通知
            result = await self.notification_service.send_notification(notification_data)
            
            if result.get("success"):
                logger.info(f"通知发送成功: {subscription_id}")
            else:
                logger.error(f"通知发送失败: {subscription_id} - {result.get('error')}")
                # 可以在这里实现通知重试逻辑
                
        except (Exception, asyncio.CancelledError) as e:
            logger.error(f"处理通知 {subscription_id} 时发生错误: {e}")
    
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
        """检查定时触发订阅"""
        try:
            from croniter import croniter
            from datetime import datetime

            subs = await redis_client.get_all_cron_subscriptions()
            now = datetime.now()
            for sub in subs:
                cron_expr = sub.get("cron")
                if not cron_expr:
                    continue
                try:
                    if not croniter.match(cron_expr, now):
                        continue
                except (ValueError, KeyError):
                    logger.warning(f"无效的cron表达式: {cron_expr} for {sub['subscription_id']}")
                    continue

                subscription_data = sub.get("data")
                if subscription_data:
                    logger.info(f"定时触发订阅: {sub['subscription_id']} ({cron_expr})")
                    await redis_client.enqueue_subscription(subscription_data)
                    await redis_client.set_subscription_status(
                        sub["subscription_id"], "pending"
                    )
                    # 一次性提醒触发后自动移除cron订阅，避免重复
                    if subscription_data.get("config", {}).get("reminder_once"):
                        await redis_client.remove_cron_subscription(sub["subscription_id"])
                        logger.info(f"一次性提醒已移除cron: {sub['subscription_id']}")
        except Exception as e:
            logger.error(f"检查定时触发时发生错误: {e}")

    async def check_lingowhale_token(self):
        """检查语鲸 token 过期状态，必要时发送警告"""
        try:
            from app.services.content_fetcher import check_lingowhale_token_expiration
            
            result = check_lingowhale_token_expiration()
            
            if result["needs_warning"]:
                logger.warning(f"语鲸 token 过期警告: {result['warning_message']}")
                await self.notification_service.send_token_expiration_warning(result["warning_message"])
            else:
                at = result["access_token"]
                auth = result["auth_token"]
                days_info = []
                if at["configured"] and at["days_remaining"] is not None:
                    days_info.append(f"access-token: {at['days_remaining']}天")
                if auth["configured"] and auth["days_remaining"] is not None:
                    days_info.append(f"auth-token: {auth['days_remaining']}天")
                if days_info:
                    logger.info(f"语鲸 token 状态正常: {', '.join(days_info)}")
        except Exception as e:
            logger.error(f"检查语鲸 token 过期时发生错误: {e}")

# 创建全局调度器实例
scheduler = Scheduler()