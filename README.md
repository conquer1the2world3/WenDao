# WenDao (闻道)

> 闻道有先后，术业有专攻。
> 承宜广开言路，开张圣听，不要引喻失义，以塞忠谏之路也。

**寓意：先听万物，再思后行，广开言路，知识沉淀。**

"闻"是听的意思，取多方面获取信息之意。先多听，再思考，形成知识沉淀。

基于 **FastAPI + Redis + Ollama** 的自动化订阅管理系统。抓取知乎热榜等数据源，经 AI 生成个性化摘要，通过 Telegram 机器人推送，支持交互式风格切换和图片浏览。

## 许可证

本项目采用 **Apache License 2.0** 开源。

- ✅ 可以自由使用、修改、分发
- ✅ 可用于商业用途
- ✅ 可以闭源发布
- ✅ 包含专利授权保护
- ❗ 要求：保留版权声明和许可证文本

详见 [LICENSE](LICENSE) 文件。

## 功能特性

### 订阅管理
- **CRUD**：创建、查询、更新、删除订阅，支持分页和按状态/类型筛选
- **手动触发**：通过 API 即时触发订阅处理
- **自动调度**：APScheduler 定时扫描 Redis 队列，处理订阅和发送通知
- **Cron 定时**：支持 cron 表达式配置定时触发
- **重试机制**：失败自动重试（可配置最大重试次数），重试超限后标记失败

### 内容处理
- **数据源**：知乎热榜 + Folo RSS 时间线 + Folo 音频播客 + 语鲸每日日报 + 通用 RSS（自部署 RSSHub / 任意源）
- **AI 摘要生成**：集成 Ollama（OpenAI 兼容 API），支持 8 种风格预设：
  - 中文：极简 / 标准 / 详细 / 幽默
  - 英文：Concise / Normal / Detailed / Humorous
- **音频转录与翻译**（Folo audios 视图）：
  - 自动检测 Folo 条目中的音频附件链接
  - **faster-whisper** 本地 GPU 转录（large-v3 模型，RTX 5060 Ti 16GB 约 30-60s 处理 30 分钟音频）
  - Ollama 生成**中文摘要** + **双语重点词汇表**
  - 专属 Telegraph 页面格式（中文摘要 + 重点词汇 + 节目信息）
  - Telegram 消息 🎧 格式推送
  - 转录结果 Redis 缓存（7 天 TTL），避免重复转录
- **自定义风格**：支持自定义 prompt 模板和 temperature
- **语言自适应**：自动检测内容语言（中文/英文），选择对应风格模板
- **Fallback 机制**：AI 调用失败时自动降级为模板回退
- **Reasoning 模型兼容**：支持 deepseek-r1 / qwen3.5 等思维链模型的 thinking 字段提取

### Telegram 推送
- **消息推送**：HTML 格式富文本消息，含热度排行、AI 摘要
- **交互按钮**：消息底部内联键盘（InlineKeyboard），按钮在当前窗口内操作：
  - 🔄 换风格：`editMessageText` 原地更新文字和键盘，不产生新消息
  - 🖼 查看图片：`sendMediaGroup` 回复到原消息线程，不生成独立窗口
- **风格循环**：normal → humorous → detailed → concise → normal
- **Telegraph 长文**：自动为每次推送创建 Telegraph 页面（含完整内容、图片、链接）
- **音频摘要消息**：🎧 格式推送音频转录内容，含中文摘要和翻译详情链接
- **轮询服务**：独立长轮询监听 callback_query，与应用同一进程运行

### RAG 检索增强生成
- **向量索引**：Ollama `qwen3-embedding:8b`（4096 维，MTEB 70.58）生成 embedding
- **混合检索**：余弦相似度（0.7） + BM25 关键词（0.3）融合打分，兼顾语义和精确匹配
- **分数阈值**：默认 0.55，低于阈值的结果自动过滤，避免噪声干扰
- **来源加权**：查询命中来源关键词（知乎/语鲸/folo 等）自动 +0.10 加分
- **BM25 纯 Python**：无外部依赖，中文重叠 bigram tokenize，支持中日韩文
- **持久化**：embeddings 和 metadata 持久化到 Redis，重启自动恢复
- **增量更新**：新推送到达时自动加入索引，BM25 索引惰性重建
- **自然语言查询**：基于历史推送内容进行问答

### Webhook 系统
- **接收端**：接收外部 Webhook，按事件类型路由（创建/更新/取消/数据更新/错误）
- **回调端**：`/callback/{id}` 端点接收回调，更新订阅状态
- **测试端**：`/test` 端点用于联调测试
- **状态查询**：查看 Webhook 服务健康状态

### 历史记录
- **存储**：Redis 存储完整推送历史（含 AI 摘要、item 列表、Telegraph 链接等）
- **查询**：分页查询，支持按订阅 ID 和来源筛选

### 监控与运维
- **健康检查**：5 个端点
  - `/health/` — 基础检查（Redis 连接、队列状态、运行时间）
  - `/health/detailed` — 详细检查（CPU/内存/磁盘/网络/进程/Redis 信息）
  - `/health/readiness` — Kubernetes 就绪探针
  - `/health/liveness` — Kubernetes 存活探针
  - `/health/metrics` — 队列指标
- **API 限流**：60 req/min per IP（健康检查端点不限流）
- **API 认证**：X-API-Key 头部验证
- **结构化日志**：按模块输出，含时间戳和级别

### 部署
- **Docker Compose**：一键部署 Redis + 应用 + 可选 Grafana 监控
- **Dockerfile**：多阶段构建，生产镜像
- **健康检查**：Docker Compose 内置 healthcheck 配置

## 技术栈

| 层级 | 技术 |
|------|------|
| 框架 | FastAPI (Python 3.11+) |
| AI | Ollama (qwen3.5:9b，可通过 `OPENAI_MODEL` 切换任意本地模型) |
| 队列 | Redis 7 (Alpine) |
| 推送 | Telegram Bot API (InlineKeyboard, sendMediaGroup, editMessageText) |
| 调度 | APScheduler (AsyncIOScheduler) |
| 音频转录 | faster-whisper (GPU/CUDA, large-v3 模型) |
| Embedding | qwen3-embedding:8b (4096 维, BM25+余弦混合检索) |
| 长文 | Telegraph API |
| HTTP | httpx + aiohttp |
| 容器 | Docker + Docker Compose |
| 监控 | Grafana (可选) |

## 快速开始

### 1. 环境准备

```bash
git clone <repository-url>
cd ai-subscription-assistant
cp .env.example .env
```

编辑 `.env`，配置必要的环境变量：

| 变量 | 说明 | 必填 |
|------|------|------|
| `OPENAI_API_KEY` | Ollama / OpenAI API 密钥 | 是 |
| `OPENAI_BASE_URL` | API 端点地址 | 否（默认 `http://localhost:11434/v1/`） |
| `TELEGRAM_BOT_TOKEN` | Telegram Bot Token | 是（推送用） |
| `TELEGRAM_CHAT_ID` | Telegram 目标聊天 ID | 是 |
| `API_KEYS` | API 密钥白名单 | 推荐 |

### 2. 使用 Docker Compose 运行

```bash
docker-compose up -d
```

启动后访问：
- API 文档：http://localhost:8000/docs
- 健康检查：http://localhost:8000/api/v1/health/

### 3. 本地开发运行

```bash
pip install -r requirements.txt
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

### GPU 加速（音频转录可选）

如需使用 Folo 音频转录功能，需要 NVIDIA GPU 和 CUDA：

```bash
# 安装 PyTorch (CUDA 12.8，支持 Blackwell/RTX 50 系列)
pip install torch torchvision torchaudio --index-url https://download.pytorch.org/whl/cu128

# 安装 faster-whisper
pip install faster-whisper

# 安装 ffmpeg（音频处理）
sudo apt install ffmpeg

# 验证 GPU 可用
python3 -c "import torch; print('CUDA:', torch.cuda.is_available(), 'GPU:', torch.cuda.get_device_name(0))"
```

首次转录会自动下载 large-v3 模型（~2.9GB）。音频转录在 RTX 5060 Ti 16GB 上处理 30 分钟播客约 30-60 秒。

### 测试

```bash
python3 -m pytest tests/ -v
```

所有 Redis 调用已 mock，无需启动 Redis。

## API 文档

| 端点 | 方法 | 描述 | 认证 |
|------|------|------|------|
| `/api/v1/subscriptions/` | POST | 创建订阅 | 是 |
| `/api/v1/subscriptions/` | GET | 订阅列表（分页+筛选） | 否 |
| `/api/v1/subscriptions/{id}` | GET | 订阅详情 | 否 |
| `/api/v1/subscriptions/{id}` | PUT | 更新订阅 | 是 |
| `/api/v1/subscriptions/{id}` | DELETE | 删除订阅 | 是 |
| `/api/v1/subscriptions/{id}/trigger` | POST | 手动触发订阅 | 是 |
| `/api/v1/subscriptions/{id}/retry` | POST | 重试订阅 | 是 |
| `/api/v1/subscriptions/{id}/status` | GET | 订阅状态 | 否 |
| `/api/v1/webhooks/receive` | POST | 接收外部 Webhook | 否 |
| `/api/v1/webhooks/test` | POST | 测试 Webhook | 否 |
| `/api/v1/webhooks/status` | GET | Webhook 服务状态 | 否 |
| `/api/v1/webhooks/callback/{id}` | POST | 回调接收 | 否 |
| `/api/v1/history/` | GET | 历史推送记录（分页） | 否 |
| `/api/v1/history/{id}` | GET | 历史详情 | 否 |
| `/api/v1/rag/query` | POST | RAG 自然语言查询 | 否 |
| `/api/v1/rag/rebuild` | POST | 重建 RAG 索引 | 否 |
| `/api/v1/rag/status` | GET | RAG 索引状态 | 否 |
| `/api/v1/lingowhale/credentials` | POST | 动态更新语鲸凭证（无需重启） | 是 |
| `/api/v1/health/` | GET | 基础健康检查 | 否 |
| `/api/v1/health/detailed` | GET | 详细健康检查 | 否 |
| `/api/v1/health/readiness` | GET | 就绪探针 | 否 |
| `/api/v1/health/liveness` | GET | 存活探针 | 否 |
| `/api/v1/health/metrics` | GET | 应用指标 | 否 |

所有 `/api/v1/health/` 端点不限流。

## 架构

```
┌──────────────┐     ┌──────────────┐     ┌──────────────┐
│  FastAPI App │────▶│  Redis 7     │────▶│  Ollama      │
│  (uvicorn)   │     │  - queue     │     │  - chat      │
│              │     │  - history   │     │  - embedding  │
│  Scheduler   │     │  - embeddings │     └──────────────┘
│  (APScheduler)│     │  - status     │
│              │     └──────────────┘
│  Polling     │           │
│  (Telegram)  │           │
└──────┬───────┘           │
       │                   ▼
       │           ┌──────────────┐
       └──────────▶│  Telegram    │
                   │  Bot API     │
                   └──────────────┘
```

### 数据流

```
触发订阅 → Redis subscription_queue
  → APScheduler 定时扫描 → 抓取内容（知乎/Folo/语鲸）
  → AI 生成摘要（指定风格）→ 创建 Telegraph 长文
  → Redis notification_queue
  → 推送到 Telegram（文字+键盘按钮）
  → 存储历史记录 + 更新 RAG 索引

音频订阅（Folo audios）额外流程：
  抓取 Folo 条目 → 提取 audio_url
  → 下载音频（httpx, 50MB 上限）
  → faster-whisper GPU 转录（large-v3）
  → Redis 缓存转录结果（7 天）
  → Ollama 中文摘要 + 双语词汇
  → 音频专属 Telegraph（中文摘要 + 重点词汇 + 节目信息）
  → Telegram 🎧 格式推送
```

## 配置说明

完整配置变量见 `.env.example`：

| 变量 | 默认值 | 说明 |
|------|--------|------|
| `APP_NAME` | AI自动化订阅助手 | |
| `DEBUG` | true | 调试模式 |
| `HOST` | 0.0.0.0 | 监听地址 |
| `PORT` | 8000 | 监听端口 |
| `FOLO_API_URL` | https://api.folo.is | Folo API 地址 |
| `FOLO_TOKEN` | — | Folo Session Token（登录 app.folo.is 后从 Cookie 获取） |
| `LINGOWHALE_API_URL` | https://api-public.lingowhale.com/api/lingowhale/v1 | 语鲸 API 地址 |
| `LINGOWHALE_TOKEN` | — | 浏览器请求头 `access-token`（必需，约 14 天有效） |
| `LINGOWHALE_AUTH_TOKEN` | — | 浏览器请求头 `auth-token`（必需，约 30 天有效；留空默认与 `LINGOWHALE_TOKEN` 相同） |
| `LINGOWHALE_B_ID` | — | 浏览器请求头 `b-id`（必需，**必须稳定不变**，否则 10010） |
| `LINGOWHALE_USER_ID` | — | `user_id`（access-token JWT 的 `Uid` 字段；留空自动从 JWT 解析） |
| `LINGOWHALE_USE_AI` | true | 语鲸日报是否启用 AI 摘要（设为 `false` 可跳过 AI 生成，直接发送原始内容） |
| `OPENAI_API_KEY` | — | Ollama/OpenAI API 密钥 |
| `OPENAI_BASE_URL` | http://localhost:11434/v1/ | Ollama 端点 |
| `OPENAI_MODEL` | qwen3.5:9b | 模型名称（本地 Ollama） |
| `EMBEDDING_MODEL` | qwen3-embedding:8b | RAG 向量模型；修改后需同步改 `EMBEDDING_DIM` |
| `EMBEDDING_DIM` | 4096 | 向量维度，与模型不匹配时启动会自动重建索引 |
| `OPENAI_MAX_TOKENS` | 500 | 最大生成 Token |
| `OPENAI_TEMPERATURE` | 0.7 | 默认温度 |
| `OLLAMA_THINK` | true | Ollama 思考模式开关。设 `false` 走原生 `/api/generate` 且 `think=false`，reasoning 模型（qwen3.5）秒级返回，摘要类任务推荐关闭 |
| `REDIS_HOST` | localhost | |
| `REDIS_PORT` | 6379 | Docker 映射 6380 |
| `REDIS_DB` | 0 | |
| `SCHEDULER_INTERVAL_MINUTES` | 5 | 调度间隔（分钟） |
| `MAX_RETRY_COUNT` | 3 | 最大重试 |
| `TELEGRAM_BOT_TOKEN` | — | Telegram Bot Token |
| `TELEGRAM_CHAT_ID` | — | 目标聊天 ID |
| `WHISPER_MODEL_SIZE` | large-v3 | faster-whisper 模型大小（tiny/base/small/medium/large-v3） |
| `WHISPER_DEVICE` | cuda | 转录推理设备（cuda 或 cpu） |
| `WEBHOOK_TIMEOUT` | 10 | Webhook 超时（秒） |
| `API_KEY_HEADER` | X-API-Key | API Key 头部 |
| `API_KEYS` | [] | 密钥白名单 |

## 项目结构

```
ai-subscription-assistant/
├── app/
│   ├── api/                    # API 路由
│   │   ├── subscriptions.py    # 订阅 CRUD + 触发/重试
│   │   ├── webhooks.py         # Webhook 接收/回调/测试
│   │   ├── health.py           # 健康检查 (5 端点)
│   │   ├── history.py          # 历史推送记录
│   │   ├── rag.py              # RAG 查询/重建/状态
│   │   └── auth.py             # API 认证
│   ├── core/
│   │   ├── config.py           # 配置（Pydantic Settings）
│   │   ├── redis_client.py     # Redis 客户端封装
│   │   ├── scheduler.py        # APScheduler 调度器
│   │   └── rate_limiter.py     # API 限流中间件
│   ├── models/
│   │   └── subscription.py     # 订阅数据模型
│   ├── schemas/
│   │   ├── subscription.py     # Pydantic 请求/响应模型
│   │   ├── history.py          # 历史记录模型
│   │   └── rag.py              # RAG 查询模型
│   ├── services/
│   │   ├── audio_transcription.py    # faster-whisper 音频转录（GPU）
│   │   ├── subscription_service.py  # 订阅处理 + 内容抓取
│   │   ├── notification_service.py  # 通知发送 (Telegram/Webhook)
│   │   ├── ai_service.py            # AI 生成 + 8 风格预设 + 音频翻译 prompt
│   │   ├── telegram_polling.py      # Telegram 交互轮询
│   │   └── rag_service.py           # RAG 向量检索
│   └── main.py                 # 应用入口 + lifespan
├── tests/
│   ├── test_audio_transcription.py # 音频转录 + 翻译 + Telegraph 格式测试
│   ├── test_subscriptions.py   # 订阅 CRUD + Webhook + 健康检查测试
│   └── test_display.py         # 推送显示 + 按钮交互测试
├── docker-compose.yml          # 完整部署编排
├── Dockerfile                  # 多阶段构建
├── .env.example                # 环境变量模板
├── requirements.txt            # Python 依赖
└── config/                     # 配置文件
```

## 使用示例

### 创建订阅

```bash
curl -X POST "http://localhost:8000/api/v1/subscriptions/" \
  -H "Content-Type: application/json" \
  -H "X-API-Key: your_api_key_here" \
  -d '{
    "name": "每日科技热点",
    "type": "news",
    "config": {"source": "zhihu_hotlist"},
    "notification_method": "telegram",
    "ai_style": "normal"
  }'
```

### 创建 Folo 订阅

```bash
curl -X POST "http://localhost:8000/api/v1/subscriptions/" \
  -H "Content-Type: application/json" \
  -H "X-API-Key: your_api_key_here" \
  -d '{
    "name": "我的 Folo 时间线",
    "type": "folo",
    "config": {
      "folo_limit": 20
    },
    "notification_method": "telegram",
    "ai_style": "normal"
  }'
```

需要在 `.env` 中配置 `FOLO_TOKEN`，或通过 `config.folo_token` 在订阅创建时传入。

### 创建 Folo 音频转录订阅

订阅 Folo 中的音频播客条目，自动下载音频 → GPU 转录 → 中文摘要 + 双语词汇 → Telegraph + Telegram：

```bash
curl -X POST "http://localhost:8000/api/v1/subscriptions/" \
  -H "Content-Type: application/json" \
  -H "X-API-Key: your_api_key_here" \
  -d '{
    "name": "我的播客转录",
    "type": "folo",
    "config": {
      "folo_view": "audios",
      "folo_limit": 5
    },
    "notification_method": "telegram",
    "ai_style": "normal"
  }'
```

**订阅处理流程**：Folo 音频条目 → 提取 `audio_url` → 下载（httpx，50MB 上限，User-Agent 模拟浏览器）→ faster-whisper GPU 转录（large-v3，float16）→ Redis 缓存（7 天 TTL）→ Ollama 翻译（中文摘要 + 10-15 个重点词汇）→ 音频专属 Telegraph 页面（中文摘要 + 重点词汇 / Key Vocabulary + 节目信息）→ Telegram 🎧 消息。

### 创建语鲸订阅

```bash
curl -X POST "http://localhost:8000/api/v1/subscriptions/" \
  -H "Content-Type: application/json" \
  -H "X-API-Key: your_api_key_here" \
  -d '{
    "name": "语鲸每日专属日报",
    "type": "lingowhale",
    "config": {
      "lingowhale_limit": 3,
      "include_detail": true
    },
    "notification_method": "telegram",
    "ai_style": "normal"
  }'
```

需要在 `.env` 中配置 `LINGOWHALE_TOKEN` + `LINGOWHALE_AUTH_TOKEN` + `LINGOWHALE_B_ID`。获取方式：
1. 浏览器登录 [lingowhale.com](https://lingowhale.com)，F12 → Network → 任意 `/lingowhale_daily/list` 请求 → Request Headers
2. 复制 `access-token` 到 `LINGOWHALE_TOKEN`（约 14 天有效）
3. 复制 `auth-token` 到 `LINGOWHALE_AUTH_TOKEN`（约 30 天有效；可与 `LINGOWHALE_TOKEN` 相同）
4. 复制 `b-id` 到 `LINGOWHALE_B_ID`（**必须保持稳定**，不要随机生成）
5. `LINGOWHALE_USER_ID` 可选；留空则自动从 `LINGOWHALE_TOKEN` 的 JWT payload `Uid` 字段解析

### 动态更新凭证 (无需重启)

#### 方式 A：API 端点

```bash
curl -X POST "http://localhost:8000/api/v1/lingowhale/credentials" \
  -H "Content-Type: application/json" \
  -H "X-API-Key: your_api_key_here" \
  -d '{
    "token": "eyJhbGc...",
    "b_id": "2820bda350df46dcb133b92b125a4977",
    "persist": true
  }'
```

`persist=true` 时写入 `.env`（重启后仍生效）；`false` 时仅运行时生效。

#### 方式 B：交互式 CLI

```bash
python -m app.scripts.setup_lingowhale
# 依次提示输入 access-token / auth-token / b-id, 立即用真实 API 验证
```

也支持命令行参数：
```bash
python -m app.scripts.setup_lingonghale --token eyJ... --b-id xxx --persist
python -m app.scripts.setup_lingowhale --reset --persist
```

token 过期时（API 返回 `code: 10010 'login id token failure'`），重新按上述步骤从浏览器复制新值即可。

### 手动触发

```bash
curl -X POST "http://localhost:8000/api/v1/subscriptions/{id}/trigger" \
  -H "X-API-Key: your_api_key_here"
```

### Telegram 交互

收到推送后，消息底部有两个按钮：

- **🔄 换风格** — 原地切换 AI 摘要风格（normal → humorous → detailed → concise → normal）
- **� 查看图片** — 在消息线程下加载图片相册

### Telegram 交互命令

Bot 还提供一组命令（与推送消息共用一个 `telegram_polling` 长轮询）：

| 命令 | 说明 |
|------|------|
| `/subscribe` | 启动交互式创建订阅（一步步引导） |
| `/list` | 列出当前所有订阅（含类型、风格、状态） |
| `/status` | 显示系统状态：队列健康 + Cron 定时表达式 + 错误状态（仅 failed/retrying/cancelled 时显示） |
| `/help` | 命令帮助 |

#### `/subscribe` 流程

发送 `/subscribe` 后，Bot 会按 5 步引导完成订阅创建，**任何时候输入 `cancel` 中断**：

```
1. 输入订阅名称: 我的语鲸日报
2. 请选择类型: 3
   1 = news        (新闻-知乎热榜)
   2 = folo        (Folo RSS 时间线)
   3 = lingowhale  (语鲸每日专属日报)  ← 新增
   4 = weather
   5 = stock
   6 = reminder
   7 = custom
3. 请选择 AI 风格: 2
   1 = concise   (极简)
   2 = normal    (标准)
   3 = detailed  (详细)
   4 = humorous  (幽默)
4. 请选择通知方式: 1
   1 = telegram
   2 = webhook
5. (仅 lingowhale) 请输入每次推送期数（0-30）: 3
   0  = 全部历史日报
   1+ = 最近 N 期
   → 创建成功
     名称: 我的语鲸日报
     类型: lingowhale
     风格: normal
     通知: telegram
     每次期数: 3
     ID: xxxxxxxx
```

`/list` 显示示例：

```
订阅列表 (共 3 条)

• 我的知乎热榜
  ID: aaa
  news | normal | active

• 我的 Folo
  ID: bbb
  folo | detailed | active

• 我的语鲸日报
  ID: ccc
  语鲸日报 | normal | active
```

**类型显示规则**：英文类型（`news`/`folo`/`weather` 等）原样透出，方便对照 API 文档；中文场景的 `lingowhale` 翻译为 `语鲸日报` 友好名。映射在 `TelegramPolling.TYPE_DISPLAY` 类常量中（fallback 模式，map 中没有就回退到原值）。

### RAG 查询历史

支持自然语言语义搜索 + 关键词精确匹配（BM25 混合检索），默认过滤低分结果。

```bash
# 语义搜索
curl -X POST "http://localhost:8000/api/v1/rag/query" \
  -H "Content-Type: application/json" \
  -d '{"question": "最近科技圈有什么大新闻？"}'

# 关键词搜索（BM25 + 来源加权优先命中语鲸记录）
curl -X POST "http://localhost:8000/api/v1/rag/query" \
  -H "Content-Type: application/json" \
  -d '{"question": "语鲸日报", "top_k": 5}'

# 调低阈值查看更多结果
curl -X POST "http://localhost:8000/api/v1/rag/query" \
  -H "Content-Type: application/json" \
  -d '{"question": "特斯拉", "score_threshold": 0.4, "top_k": 10}'
```

## 已知限制

- `app.worker` 模块已声明但未实现（docker-compose 声明的 worker 服务不可用）
- 通知方式仅 Telegram 和 Webhook 已实现（Email/SMS/WebSocket 为接口预留）
- 无 CI/CD 配置
- 无 `pyproject.toml` / `setup.cfg` / `Makefile`
- faster-whisper 转录依赖 GPU（Blackwell/Ampere/Ada 架构），CPU 也可用但速度较慢
- 音频转录功能需要本地部署 faster-whisper，不适用于 Docker 轻量部署（需 NVIDIA Container Toolkit）

## 订阅类型

| 类型 | 说明 | 实现状态 |
|------|------|---------|
| `news` | 新闻订阅（知乎热榜） | 已实现 |
| `weather` | 天气订阅 | 接口预留 |
| `stock` | 股票订阅 | 接口预留 |
| `reminder` | 提醒订阅 | 接口预留 |
| `monitoring` | 监控订阅 | 接口预留 |
| `custom` | 自定义订阅 | 接口预留 |
| `folo` | Folo RSS 时间线订阅（支持文章/社交/通知/音频播客视图） | 已实现 |
| `lingowhale` | 语鲸 (lingowhale.com) 每日专属日报 | 已实现 |
| `rss` | 通用 RSS 订阅（自部署 RSSHub / 任意 RSS/Atom 源，轮询去重只推新内容） | 已实现 |

## 开发指南

### 添加新的数据源

1. 在 `ContentFetcher` 中添加 `fetch_xxx()` 数据抓取方法
2. 在 `SubscriptionService` 中添加新的 `_process_xxx_subscription()` 方法
3. 在 `process_subscription()` 的路由分支中注册新的类型

### 添加新的 AI 风格

1. 在 `ai_service.py` 的 `STYLE_PRESETS` 中添加新条目（含 `prompt`、`temperature`、`max_tokens`）
2. 支持中文和英文双语风格

### 添加新的通知方式

1. 在 `NotificationMethod` 枚举中添加新类型
2. 在 `NotificationService.send_notification()` 中添加对应的 `_send_xxx_notification()` 方法
