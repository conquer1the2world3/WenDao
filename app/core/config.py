from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field, field_validator
from typing import Optional, Union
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
    VERSION: str = "2.0.0"
    DEBUG: bool = True
    HOST: str = "0.0.0.0"
    PORT: int = 8000

    # OpenAI配置（默认/通用主模型，如本地 Ollama qwen3.5:9b）
    OPENAI_API_KEY: str = ""
    OPENAI_BASE_URL: str = "https://api.openai.com/v1"
    OPENAI_MODEL: str = "gpt-3.5-turbo"
    OPENAI_MAX_TOKENS: int = 500
    OPENAI_TEMPERATURE: float = 0.7
    OLLAMA_THINK: bool = True

    # Pass-1 轻量评分模型配置（留空自动回退到 OPENAI_*；推荐 Ollama qwen3.5:9b + think=false）
    SCORING_API_KEY: str = ""
    SCORING_BASE_URL: str = ""
    SCORING_MODEL: str = ""
    SCORING_THINK: bool = False
    SCORING_CONCURRENCY: int = 2

    # Pass-2 深度摘要/富化大模型配置（留空自动回退到 OPENAI_*；支持任意 OpenAI 兼容高上下文端点）
    ENRICH_API_KEY: str = ""
    ENRICH_BASE_URL: str = ""
    ENRICH_MODEL: str = ""
    ENRICH_MAX_CONTEXT_CHARS: int = 32000

    # RAG 向量模型（Ollama /api/embeddings）。修改模型后需同步调整 EMBEDDING_DIM，
    # 维度不匹配时启动会自动清空 rag:embeddings 并重建索引。
    EMBEDDING_MODEL: str = "qwen3-embedding:8b"
    EMBEDDING_DIM: int = 4096

    # PostgreSQL + pgvector 配置
    DATABASE_URL: str = "postgresql+asyncpg://wendao:wendao@localhost:5432/wendao"
    DB_POOL_SIZE: int = 10
    DB_MAX_OVERFLOW: int = 20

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
    SUBSCRIPTION_CONCURRENCY: int = 2  # 队列有界并发数（防止慢任务如音频转写阻塞其他订阅）
    NOTIFICATION_MAX_RETRIES: int = 3  # 通知发送失败重试次数

    # Webhook配置
    WEBHOOK_TIMEOUT: int = 10  # 超时时间（秒）
    DEFAULT_WEBHOOK_URL: Optional[str] = None
    WEBHOOK_PLATFORM: str = "generic"  # generic / feishu / lark / dingtalk / slack / discord

    # 邮件通知与 IMAP 自治订阅配置（可选，默认关闭）
    EMAIL_SMTP_HOST: str = ""
    EMAIL_SMTP_PORT: int = 465
    EMAIL_USERNAME: str = ""
    EMAIL_PASSWORD: str = ""
    EMAIL_FROM: str = ""
    EMAIL_TO: Union[list[str], str] = []
    EMAIL_IMAP_ENABLED: bool = False
    EMAIL_IMAP_HOST: str = ""
    EMAIL_IMAP_PORT: int = 993

    # Telegram配置
    TELEGRAM_BOT_TOKEN: str = ""
    TELEGRAM_CHAT_ID: str = ""
    TELEGRAM_ALLOWED_CHAT_IDS: Union[list[str], str] = []

    # Telegraph配置（留空时自动创建并缓存在 Redis 中复用）
    TELEGRAPH_ACCESS_TOKEN: str = ""
    # Telegram CDN (cdn*.telesco.pe) 图片代理模板：解决 tg CDN 短期过期 404 及国内不可达问题（留空则直连原链接）
    TG_IMAGE_PROXY_TEMPLATE: str = "https://wsrv.nl/?url={url}&maxage=31d"

    # Folo 数据源配置
    FOLO_API_URL: str = "https://api.folo.is"
    FOLO_TOKEN: str = ""

    # 语鲸 (lingowhale.com) 数据源配置
    LINGOWHALE_API_URL: str = "https://api-public.lingowhale.com/api/lingowhale/v1"
    LINGOWHALE_PASSPORT_URL: str = "https://api-passport.shenyandayi.com"
    LINGOWHALE_USER_ID: str = ""
    LINGOWHALE_TOKEN: str = ""
    LINGOWHALE_AUTH_TOKEN: str = ""
    LINGOWHALE_B_ID: str = ""
    LINGOWHALE_GUEST_ID: str = ""
    LINGOWHALE_TRACE_ID: str = ""
    LINGOWHALE_AUTO_REFRESH: bool = True
    LINGOWHALE_REFRESH_THRESHOLD_DAYS: int = 3

    # RSS 数据源配置（可改为自部署 RSSHub 地址或任意 RSS/Atom 源）
    RSSHUB_BASE_URL: str = "https://rsshub.app"
    RSS_DEFAULT_LIMIT: int = 10

    # Whisper (faster-whisper) 音频转录配置
    WHISPER_MODEL_SIZE: str = "large-v3"   # tiny/base/small/medium/large-v3
    WHISPER_DEVICE: str = "cuda"           # cpu or cuda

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
    API_KEYS: Union[list[str], str] = []  # 允许的API密钥列表
    JWT_SECRET: str = ""  # 预留 JWT 扩展位（后续多用户支持）
    JWT_ALGORITHM: str = "HS256"
    ALLOWED_PRIVATE_HOSTS: Union[list[str], str] = []  # 显式信任的自建内网域名/IP（SSRF白名单）

    @field_validator("TELEGRAM_ALLOWED_CHAT_IDS", "ALLOWED_PRIVATE_HOSTS", "EMAIL_TO", "API_KEYS", mode="before")
    @classmethod
    def _parse_str_list(cls, v):
        if v is None or v == "":
            return []
        if isinstance(v, str):
            return [item.strip() for item in v.split(",") if item.strip()]
        if isinstance(v, list):
            return [str(item).strip() for item in v if str(item).strip()]
        return v

# 创建全局配置实例
settings = Settings()