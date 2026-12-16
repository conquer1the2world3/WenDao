import redis.asyncio as redis
import json
import logging
from datetime import datetime, timedelta
from typing import Any, Optional, List, Dict
from app.core.config import settings

logger = logging.getLogger(__name__)

class RedisClient:
    """Redis客户端封装"""
    
    def __init__(self):
        self.redis: Optional[redis.Redis] = None
        
    async def connect(self):
        """连接Redis"""
        try:
            self.redis = redis.Redis(
                host=settings.REDIS_HOST,
                port=settings.REDIS_PORT,
                db=settings.REDIS_DB,
                password=settings.REDIS_PASSWORD,
                decode_responses=True,
                socket_connect_timeout=5,
                socket_timeout=5,
                retry_on_timeout=True
            )
            # 测试连接
            await self.redis.ping()
            logger.info(f"成功连接到Redis: {settings.REDIS_HOST}:{settings.REDIS_PORT}")
        except Exception as e:
            logger.error(f"Redis连接失败: {e}")
            raise
    
    async def disconnect(self):
        """断开Redis连接"""
        if self.redis:
            await self.redis.close()
            logger.info("Redis连接已关闭")
    
    async def enqueue_subscription(self, subscription_data: Dict[str, Any]) -> bool:
        """将订阅任务加入队列"""
        try:
            await self.redis.lpush(
                settings.REDIS_SUBSCRIPTION_QUEUE,
                json.dumps(subscription_data)
            )
            logger.debug(f"订阅任务已加入队列: {subscription_data.get('id')}")
            return True
        except Exception as e:
            logger.error(f"加入订阅队列失败: {e}")
            return False
    
    async def dequeue_subscription(self) -> Optional[Dict[str, Any]]:
        """从队列获取订阅任务"""
        try:
            data = await self.redis.rpop(settings.REDIS_SUBSCRIPTION_QUEUE)
            if data:
                return json.loads(data)
            return None
        except json.JSONDecodeError as e:
            logger.error(f"JSON解析失败: {e}")
            return None
        except Exception as e:
            logger.error(f"获取订阅队列失败: {e}")
            return None

    async def dequeue_subscription_reliable(self) -> tuple[Optional[Dict[str, Any]], Optional[str]]:
        """使用 LMOVE 原子移入 processing 队列，防止进程崩溃丢失在途任务。"""
        if not self.redis:
            return None, None
        proc_key = f"{settings.REDIS_SUBSCRIPTION_QUEUE}:processing"
        try:
            if hasattr(self.redis, "lmove"):
                raw = await self.redis.lmove(
                    settings.REDIS_SUBSCRIPTION_QUEUE, proc_key, "RIGHT", "LEFT"
                )
            else:
                raw = await self.redis.rpop(settings.REDIS_SUBSCRIPTION_QUEUE)
            if not raw:
                return None, None
            return json.loads(raw), raw
        except json.JSONDecodeError as e:
            logger.error(f"可靠出队 JSON 解析失败: {e}")
            if raw:
                await self.ack_subscription(raw)
            return None, None
        except Exception as e:
            logger.error(f"可靠出队失败: {e}")
            return None, None

    async def ack_subscription(self, raw_payload: Optional[str]) -> bool:
        """确认任务处理完成，从 processing 队列移除。"""
        if not raw_payload or not self.redis:
            return False
        proc_key = f"{settings.REDIS_SUBSCRIPTION_QUEUE}:processing"
        try:
            await self.redis.lrem(proc_key, 1, raw_payload)
            return True
        except Exception as e:
            logger.warning(f"ACK 订阅任务失败: {e}")
            return False

    async def recover_inflight_subscriptions(self) -> int:
        """服务重启时将上次异常中断遗留在 processing 队列的任务放回主队列。"""
        if not self.redis or not hasattr(self.redis, "lmove"):
            return 0
        proc_key = f"{settings.REDIS_SUBSCRIPTION_QUEUE}:processing"
        recovered = 0
        try:
            while True:
                moved = await self.redis.lmove(
                    proc_key, settings.REDIS_SUBSCRIPTION_QUEUE, "RIGHT", "LEFT"
                )
                if not moved:
                    break
                recovered += 1
            if recovered:
                logger.info(f"已从 processing 队列恢复 {recovered} 条未完成订阅任务")
        except Exception as e:
            logger.warning(f"恢复 processing 队列任务失败: {e}")
        return recovered
    
    async def enqueue_notification(self, notification_data: Dict[str, Any]) -> bool:
        """将通知任务加入队列"""
        try:
            await self.redis.lpush(
                settings.REDIS_NOTIFICATION_QUEUE,
                json.dumps(notification_data)
            )
            logger.debug(f"通知任务已加入队列: {notification_data.get('subscription_id')}")
            return True
        except Exception as e:
            logger.error(f"加入通知队列失败: {e}")
            return False
    
    async def dequeue_notification(self) -> Optional[Dict[str, Any]]:
        """从队列获取通知任务"""
        try:
            data = await self.redis.rpop(settings.REDIS_NOTIFICATION_QUEUE)
            if data:
                return json.loads(data)
            return None
        except json.JSONDecodeError as e:
            logger.error(f"JSON解析失败: {e}")
            return None
        except Exception as e:
            logger.error(f"获取通知队列失败: {e}")
            return None
    
    async def set_subscription_status(self, subscription_id: str, status: str, data: Optional[Dict] = None) -> bool:
        """设置订阅状态"""
        try:
            key = f"subscription:{subscription_id}:status"
            value = {"status": status, "updated_at": self._get_timestamp()}
            if data:
                value.update(data)
            await self.redis.set(key, json.dumps(value), ex=86400)  # 24小时过期
            return True
        except Exception as e:
            logger.error(f"设置订阅状态失败: {e}")
            return False
    
    async def get_subscription_status(self, subscription_id: str) -> Optional[Dict[str, Any]]:
        """获取订阅状态"""
        try:
            key = f"subscription:{subscription_id}:status"
            data = await self.redis.get(key)
            if data:
                return json.loads(data)
            return None
        except Exception as e:
            logger.error(f"获取订阅状态失败: {e}")
            return None
    
    async def add_retry_count(self, subscription_id: str) -> int:
        """增加重试计数"""
        try:
            key = f"subscription:{subscription_id}:retry"
            count = await self.redis.incr(key)
            await self.redis.expire(key, 3600)  # 1小时过期
            return count
        except Exception as e:
            logger.error(f"增加重试计数失败: {e}")
            return 0
    
    async def get_retry_count(self, subscription_id: str) -> int:
        """获取重试计数"""
        try:
            key = f"subscription:{subscription_id}:retry"
            count = await self.redis.get(key)
            return int(count) if count else 0
        except Exception as e:
            logger.error(f"获取重试计数失败: {e}")
            return 0
    
    async def clear_retry_count(self, subscription_id: str) -> bool:
        """清除重试计数"""
        try:
            key = f"subscription:{subscription_id}:retry"
            await self.redis.delete(key)
            return True
        except Exception as e:
            logger.error(f"清除重试计数失败: {e}")
            return False

    async def save_cron_subscription(self, subscription_id: str, cron_expression: str, data: Dict[str, Any]) -> bool:
        """保存定时订阅配置到Redis"""
        try:
            key = "cron_subscriptions"
            value = json.dumps({"cron": cron_expression, "data": data})
            await self.redis.hset(key, subscription_id, value)
            return True
        except Exception as e:
            logger.error(f"保存定时订阅失败: {e}")
            return False

    async def remove_cron_subscription(self, subscription_id: str) -> bool:
        """删除定时订阅配置"""
        try:
            await self.redis.hdel("cron_subscriptions", subscription_id)
            return True
        except Exception as e:
            logger.error(f"删除定时订阅失败: {e}")
            return False

    async def get_all_cron_subscriptions(self) -> list:
        """获取所有定时订阅"""
        try:
            data = await self.redis.hgetall("cron_subscriptions")
            result = []
            for sub_id, value in data.items():
                parsed = json.loads(value)
                result.append({
                    "subscription_id": sub_id,
                    "cron": parsed["cron"],
                    "data": parsed["data"],
                })
            return result
        except Exception as e:
            logger.error(f"获取定时订阅列表失败: {e}")
            return []

    async def get_subscription_data(self, subscription_id: str) -> Optional[Dict[str, Any]]:
        """从Redis获取订阅完整数据"""
        try:
            key = f"subscription:{subscription_id}:data"
            data = await self.redis.get(key)
            if data:
                return json.loads(data)
            return None
        except Exception as e:
            logger.error(f"获取订阅数据失败: {e}")
            return None

    async def save_subscription_data(self, subscription_id: str, data: Dict[str, Any]) -> bool:
        """保存订阅完整数据到Redis"""
        try:
            key = f"subscription:{subscription_id}:data"
            await self.redis.set(key, json.dumps(data))
            await self.redis.sadd("subscription:ids", subscription_id)
            return True
        except Exception as e:
            logger.error(f"保存订阅数据失败: {e}")
            return False

    async def get_all_subscription_ids(self) -> List[str]:
        """获取所有订阅ID列表（使用SCAN安全扫描）"""
        try:
            ids = await self.redis.smembers("subscription:ids")
            return list(ids)
        except Exception as e:
            logger.error(f"获取订阅ID列表失败: {e}")
            return []

    async def remove_subscription_id(self, subscription_id: str) -> bool:
        """从订阅ID集合中移除"""
        try:
            await self.redis.srem("subscription:ids", subscription_id)
            return True
        except Exception as e:
            logger.error(f"移除订阅ID失败: {e}")
            return False

    async def save_history(self, record: Dict[str, Any]) -> bool:
        """保存推送历史记录"""
        try:
            hid = record["id"]
            ts = record.get("created_at", self._get_timestamp())
            sub_id = record.get("subscription_id", "unknown")
            score = -1  # 排序用，不要也行
            import time
            score = time.time()

            await self.redis.set(f"history:{hid}", json.dumps(record), ex=86400 * 90)
            await self.redis.zadd("history:all", {hid: score})
            await self.redis.zadd(f"history:sub:{sub_id}", {hid: score})
            return True
        except Exception as e:
            logger.error(f"保存历史记录失败: {e}")
            return False

    async def get_history_ids(self, subscription_id: str = "", offset: int = 0, limit: int = 1000) -> List[str]:
        """获取历史记录ID列表（按时间倒序）"""
        try:
            key = f"history:sub:{subscription_id}" if subscription_id else "history:all"
            ids = await self.redis.zrevrange(key, offset, offset + limit - 1)
            return ids
        except Exception as e:
            logger.error(f"获取历史ID列表失败: {e}")
            return []

    async def get_history_item(self, history_id: str) -> Optional[Dict[str, Any]]:
        """获取单条历史记录"""
        try:
            data = await self.redis.get(f"history:{history_id}")
            if data:
                return json.loads(data)
            return None
        except Exception as e:
            logger.error(f"获取历史记录失败: {e}")
            return None

    async def get_all_history(self) -> List[Dict[str, Any]]:
        """获取全部历史记录（用于RAG重建索引）"""
        try:
            ids = await self.redis.zrevrange("history:all", 0, -1)
            results = []
            for hid in ids:
                raw = await self.get_history_item(hid)
                if raw:
                    results.append(raw)
            return results
        except Exception as e:
            logger.error(f"获取全部历史记录失败: {e}")
            return []

    async def set_cache(self, key: str, value: Any, ttl: int) -> bool:
        """通用缓存写入"""
        try:
            await self.redis.set(key, json.dumps(value), ex=ttl)
            return True
        except Exception as e:
            logger.warning(f"缓存写入失败 {key}: {e}")
            return False

    async def get_cache(self, key: str) -> Optional[Any]:
        """通用缓存读取"""
        try:
            data = await self.redis.get(key)
            return json.loads(data) if data else None
        except Exception as e:
            logger.warning(f"缓存读取失败 {key}: {e}")
            return None

    async def clear_cache_pattern(self, pattern: str) -> bool:
        """清除匹配某个模式的所有缓存键"""
        try:
            cursor = 0
            while True:
                cursor, keys = await self.redis.scan(cursor=cursor, match=pattern, count=100)
                if keys:
                    await self.redis.delete(*keys)
                    logger.debug(f"清除缓存: {pattern} -> {len(keys)} 个键")
                if cursor == 0:
                    break
            return True
        except Exception as e:
            logger.warning(f"清除缓存失败 {pattern}: {e}")
            return False

    def _get_timestamp(self) -> str:
        """获取当前时间戳"""
        return datetime.now().isoformat()


def ttl_until_midnight() -> int:
    """到次日零点的剩余秒数"""
    now = datetime.now()
    tomorrow = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    return int((tomorrow - now).total_seconds())


# 创建全局Redis客户端实例
redis_client = RedisClient()