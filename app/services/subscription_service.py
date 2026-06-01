import asyncio
import logging
from typing import Dict, Any

from app.core.redis_client import redis_client
from app.models.subscription import Subscription, SubscriptionStatus
from app.services.content_fetcher import ContentFetcher, normalize_folo_view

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
            else:
                result = await self._process_custom_subscription(subscription_data)
            
            # 设置状态为已完成
            await redis_client.set_subscription_status(
                subscription_id,
                SubscriptionStatus.COMPLETED.value
            )

            return result
            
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
        """处理新闻订阅（知乎热榜）"""
        result = await self.content_fetcher.fetch_zhihu_hotlist(limit=20)
        if result.get("success"):
            items = result.get("items", [])[:10]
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
        # 回退：返回错误信息，让重试机制处理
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
        cursor = config.get("cursor")  # 来自分页的 cursor，可选

        # 分页模式：统一 page_size=50，覆盖 view-specific limit
        limit = 50
        unread_only = True

        result = await self.content_fetcher.fetch_folo_timeline(
            token=token, limit=limit, view=folo_view, unread_only=unread_only,
            cursor=cursor,
        )
        if result.get("success"):
            items = result.get("items", [])
            next_cursor = result.get("next_cursor")
            source_name = data.get("name", "Folo 时间线")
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