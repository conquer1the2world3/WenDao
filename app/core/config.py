from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field, field_validator
from typing import Optional
import os

class Settings(BaseSettings):
    """应用配置"""

    model_config = SettingsConfigDict(
        env_file=".env",
        case_sensitive=True,
        extra="ignore",
    )

    # 应用配置
    APP_NAME: str = "AI自动化订阅助手"
    VERSION: str = "1.0.0"
    DEBUG: bool = True
    HOST: str = "0.0.0.0"
    PORT: int = 8000

    # OpenAI配置
    OPENAI_API_KEY: str = ""
    OPENAI_BASE_URL: str = "https://api.openai.com/v1"
    OPENAI_MODEL: str = "gpt-3.5-turbo"
    OPENAI_MAX_TOKENS: int = 500
    OPENAI_TEMPERATURE: float = 0.7
    OLLAMA_THINK: bool = True

    # Redis配置
    REDIS_HOST: str = "localhost"
    REDIS_PORT: int = 6379
    REDIS_DB: int = 0
    REDIS_PASSWORD: Optional[str] = None
    REDIS_SUBSCRIPTION_QUEUE: str = "subscription_queue"
    REDIS_NOTIFICATION_QUEUE: str = "notification_queue"

    # 任务调度配置
    SCHEDULER_INTERVAL_MINUTES: float = 5  # 检查订阅状态的间隔（分钟）
    MAX_RETRY_COUNT: int = 3  # 最大重试次数

    # Webhook配置
    WEBHOOK_TIMEOUT: int = 10  # 超时时间（秒）
    DEFAULT_WEBHOOK_URL: Optional[str] = None

    # Telegram配置
    TELEGRAM_BOT_TOKEN: str = ""
    TELEGRAM_CHAT_ID: str = ""

    # Folo 数据源配置
    FOLO_API_URL: str = "https://api.folo.is"
    FOLO_TOKEN: str = ""

    # 语鲸 (lingowhale.com) 数据源配置
    LINGOWHALE_API_URL: str = "https://api-public.lingowhale.com/api/lingowhale/v1"
    LINGOWHALE_USER_ID: str = ""
    LINGOWHALE_TOKEN: str = ""
    LINGOWHALE_AUTH_TOKEN: str = ""
    LINGOWHALE_B_ID: str = ""
    LINGOWHALE_GUEST_ID: str = ""
    LINGOWHALE_TRACE_ID: str = ""

    # RSS 数据源配置（自部署 RSSHub + 任意 RSS/Atom 源）
    RSSHUB_BASE_URL: str = "https://rsshub.002724.xyz:16666"
    RSS_DEFAULT_LIMIT: int = 10

    # Whisper (faster-whisper) 音频转录配置
    WHISPER_MODEL_SIZE: str = "large-v3"   # tiny/base/small/medium/large-v3
    WHISPER_DEVICE: str = "cuda"           # cpu or cuda (RTX 5060 Ti 16GB)

    # 代理配置（用于 aiohttp 外部 API 调用）
    PROXY_URL: Optional[str] = None

    @field_validator("PROXY_URL")
    @classmethod
    def _empty_proxy_to_none(cls, v: Optional[str]) -> Optional[str]:
        # .env 中 PROXY_URL= 或 http_proxy 环境变量空串 → None（aiohttp 要求 None 才不走代理）
        if v is not None and v.strip() == "":
            return None
        return v

    # Telegram Bot 命令 → 本地 API 调用
    API_BASE_URL: str = "http://localhost:8000"

    # 安全配置
    API_KEY_HEADER: str = "X-API-Key"
    API_KEYS: list = []  # 允许的API密钥列表

# 创建全局配置实例
settings = Settings()