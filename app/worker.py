import asyncio
import logging
import signal

from app.core.redis_client import redis_client
from app.core.scheduler import scheduler
from app.services.telegram_polling import TelegramPolling

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)

telegram_polling = TelegramPolling()
shutdown_event = asyncio.Event()


def handle_signal(sig, frame):
    logger.info(f"收到信号 {sig}, 正在关闭...")
    shutdown_event.set()


async def process_subscription_queue():
    """复用 scheduler.process_subscription + LMOVE 可靠出队，确保与主服务保持单一事实源。"""
    while not shutdown_event.is_set():
        raw_payload = None
        try:
            data, raw_payload = await redis_client.dequeue_subscription_reliable()
            if data:
                try:
                    await scheduler.process_subscription(data)
                finally:
                    if raw_payload:
                        await redis_client.ack_subscription(raw_payload)
            else:
                await asyncio.sleep(1)
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.error(f"处理订阅队列时出错: {e}")
            await asyncio.sleep(5)


async def process_notification_queue():
    """复用 scheduler.process_notification 处理通知队列。"""
    while not shutdown_event.is_set():
        try:
            data = await redis_client.dequeue_notification()
            if data:
                await scheduler.process_notification(data)
            else:
                await asyncio.sleep(1)
        except asyncio.CancelledError:
            break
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
