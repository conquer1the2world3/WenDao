import asyncio
import logging
import signal
import sys

from app.core.config import settings
from app.core.redis_client import redis_client
from app.services.subscription_service import SubscriptionService
from app.services.notification_service import NotificationService
from app.services.ai_service import AIService
from app.services.telegram_polling import TelegramPolling

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)

subscription_service = SubscriptionService()
notification_service = NotificationService()
ai_service = AIService()
telegram_polling = TelegramPolling()

shutdown_event = asyncio.Event()

def handle_signal(sig, frame):
    logger.info(f"收到信号 {sig}, 正在关闭...")
    shutdown_event.set()

async def process_subscription_queue():
    while not shutdown_event.is_set():
        try:
            data = await redis_client.dequeue_subscription()
            if data:
                subscription_id = data.get("id")
                logger.info(f"处理订阅: {subscription_id}")
                result = await subscription_service.process_subscription(data)
                if result.get("success") and result.get("needs_notification"):
                    notification_payload = result.get("data", {})

                    if data.get("type") == "reminder":
                        notification_payload["ai_summary"] = notification_payload.get("reminder_message", "提醒事项")
                    elif notification_payload.get("skip_ai") and notification_payload.get("ai_summary"):
                        logger.info(f"订阅自带内容，跳过AI: {subscription_id}")
                    else:
                        ai_context = {
                            "type": data.get("type"),
                            "data": notification_payload,
                            "subscription_name": data.get("name"),
                            "ai_style": data.get("ai_style", "normal"),
                            "ai_temperature": data.get("ai_temperature"),
                            "ai_prompt_template": data.get("ai_prompt_template"),
                        }
                        ai_result = await ai_service.generate_notification_content(ai_context)
                        if ai_result.get("success"):
                            notification_payload["ai_summary"] = ai_result["content"]
                            logger.info(f"AI内容生成成功: {subscription_id}")

                    notification_data = {
                        "subscription_id": subscription_id,
                        "type": "telegram",
                        "ai_style": data.get("ai_style", "normal"),
                        "data": notification_payload,
                    }
                    await redis_client.enqueue_notification(notification_data)
            else:
                await asyncio.sleep(1)
        except Exception as e:
            logger.error(f"处理订阅队列时出错: {e}")
            await asyncio.sleep(5)

async def process_notification_queue():
    while not shutdown_event.is_set():
        try:
            data = await redis_client.dequeue_notification()
            if data:
                logger.info(f"发送通知: {data.get('subscription_id')}")
                await notification_service.send_notification(data)
            else:
                await asyncio.sleep(1)
        except Exception as e:
            logger.error(f"处理通知队列时出错: {e}")
            await asyncio.sleep(5)

async def main():
    logger.info("Worker 服务启动")
    await redis_client.connect()
    logger.info("Redis 连接成功")

    tasks = [
        asyncio.create_task(process_subscription_queue()),
        asyncio.create_task(process_notification_queue()),
    ]

    await telegram_polling.start()

    await shutdown_event.wait()

    await telegram_polling.stop()
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    await redis_client.disconnect()
    logger.info("Worker 服务已关闭")

if __name__ == "__main__":
    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)
    asyncio.run(main())
