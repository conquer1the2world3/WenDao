# WenDao (闻道)

> 闻道有先后，术业有专攻。  
> 诚宜开张圣听，以光先帝遗德，恢弘志士之气。

**寓意：先听万物，再思后行，广开言路，知识沉淀。**

**WenDao (闻道)** 是一个基于 **FastAPI + Redis + 双层 LLM + RAG + MCP** 的自动化信息订阅、智能筛选、深度富化与多端推送系统。支持知乎热榜、Folo 时间线（文章 / 社媒 / 通知 / 英文播客）、语鲸每日日报及任意 RSS/RSSHub 源，内置交互式 Telegram Bot 控制台、Telegraph 长文排版、语义历史记忆与原生 MCP 服务器。

---

## 核心特性（v1.0.0）

### 1. 多源采集与内容抽取
- **知乎热榜**：全站热榜抓取、热度提取与持久去重。
- **Folo 时间线**：支持 `articles`、`social`、`notifications`、`audios` 等视图，自动分页翻页（cursor）、已读同步与一键撤销已读（支持单选/全部撤销）。
- **英文播客转录翻译**（Folo `audios` 视图）：自动下载音频并用本地 `faster-whisper`（支持 `distil-large-v3` / `medium` / `large-v3`，CPU 或 CUDA）转写，生成中文摘要、双语重点词汇表与完整英中对照 Telegraph 长文，7 天 Redis 缓存避免重复转写。
- **语鲸每日日报**：自动拉取日报详情与单篇全文（`/entry_detail/get`），保留核心观点、完整正文与真实原文链接（替代体验较差的移动端中转页）。
- **通用 RSS / RSSHub**：支持任意 RSS/Atom 地址或 RSSHub 路由，内置 SSRF 逐跳校验、按域名锁 + HTTP 429 `Retry-After` 退避，以及可选正文全文抽取（Trafilatura 带进程锁 + 内置 HTMLParser 兜底）。

### 2. 双层 AI 管线与声明式 Profile
- **双模型分层路由**：
  - **Pass-1 快速评分层 (`SCORING_*`)**：可使用轻量本地模型（如 Ollama `qwen3.5:9b`，自动关闭 `think`）对候选条目并发打分（0–10）、提取一句话要点与标签，并支持 5 策略 JSON 解析与 Pydantic `temperature=0` 自修复。
  - **Pass-2 深度富化层 (`ENRICH_*`)**：可使用高上下文模型（如 `qwen4` / GPT / Claude / DeepSeek 兼容端点）对 Top-N 高分条目做**块级隔离富化**（核心摘要、趋势影响、接入 RAG `history_search` 的历史前情提要）。
  - 任一分层端点异常时自动回退至主 `OPENAI_*` 端点；内置 LLM 参数能力探测锁存与 Token 用量统计。
- **声明式内容 Profile (`profiles/`)**：内置 `zhihu`、`rss-tech`、`folo-article`、`folo-social`、`lingowhale` 5 套可热扩展模板（`profile.json` + `analysis.md` + `enrichment.md` + `match.md`），支持 `prefix` / `head-middle-tail` 采样策略。
- **多层去重与配额均衡**：
  - URL 规范化（去除 `utm_*`/`fbclid`/`spm` 等追踪参数）与跨源合并
  - Redis 持久化已见去重（`dedup_seen`）
  - 单次 LLM 语义主题去重（Union-Find 聚类合并同主题重复报道，`topic_dedup`）
  - 分类/来源配额均衡（`max_items` / `category_limits`）
- **被 Pass 条目兜底保留**：低分或超额未入选的条目不会静默丢失，而是按评分由高到低附于 Telegraph 页末的「📎 其他未入选内容速览」区（含主题/来源分布、评分、一句话要点与原文链接）；Folo 源默认一并标记已读并支持一键撤销，避免死循环重复评分。

### 3. 交互式 Telegram Bot 与 Telegraph 体验
- **零复制 ID 全按钮交互**：
  - `/menu`（`/start`）：图形化主菜单入口
  - `/list`：分页卡片列表，点击订阅弹出单条操作卡（触发 / 重试 / 启停 / 配置 / 历史 / 删除）
  - `/config`：可视化修改评分阈值、最大条数、持久去重、主题去重、深度富化、全文抽取、AI 风格、定时 Cron、以及完整回显自定义评分标准（内置「宽松精选 / 硬核技术AI / 均衡保量」一键模板）
  - `/subscribe` & **精选预设**：内置 7 套开箱即用预设，支持中英文标签匹配与一键创建
  - `/addrss`、`/rag`、`/history`、`/health`：均支持无参引导输入与内联按钮翻页
- **每条推送底部自带 `⚙️ 配置` 按钮**：点击后新发独立配置面板，不覆盖原推送正文；同时提供 `🔄 换风格`（`normal → humorous → detailed → concise`）、Folo `⏭️ 下一页` 与 `↩️ 撤销已读`。
- **Telegraph 排版优化**：
  - 先看摘要再读正文：评分、快讯要点与前情提要展示在图片和正文之前
  - 修复 `<p><img></p>` 导致 Telegraph 将图片踢到文末的排版问题，严格保留图文顺序与 60KB 自动分页
  - 内置 `TG_IMAGE_PROXY_TEMPLATE`（默认 `wsrv.nl` 31 天 CDN 缓存）解决 `cdn*.telesco.pe` 图片短期 404 及不可达问题

### 4. 双路 RAG 语义记忆
- 向量检索（如 `qwen3-embedding:8b`）与纯 Python BM25（支持中文 bigram）双路召回融合（0.7 向量 + 0.3 BM25），自动按来源加权、90 天孤儿清理与后台异步重建。
- 同时服务 `/rag` 问答与 Pass-2 富化阶段的 `history_search` 前情检索工具。

### 5. 原生 MCP 服务器（`python -m app.mcp`）
- 面向外部 AI 客户端（Hermes / Claude Desktop / Cursor / Antigravity 等）暴露 **16 个结构化工具** 与 **4 个 MCP Resources**（`sub://server/info`、`sub://metrics`、`sub://subscriptions`、`sub://presets`），覆盖订阅 CRUD、预设推荐、配置热修改、触发/重试、历史查询、RAG 问答、系统监控与阶段化运行快照（`RunStore`）。
- 兼容 `mcp 1.x`（`FastMCP`）与 `mcp 2.x`（`MCPServer`），详见 [app/mcp/README.md](app/mcp/README.md)。

### 6. 多渠道通知与可靠调度
- **可靠队列与有界并发**：Redis `LMOVE` 可靠出队 + 启动自动恢复 `processing` 中断任务 + 并发信号量 + 通知失败重试 + 卡住超时自动告警。
- **Webhook 平台适配**：原生支持飞书（Card 2.0）、钉钉、Slack、Discord 与通用 JSON Webhook，自动识别 2xx 业务错误码。
- **邮件通知与 IMAP 自治订阅（可选）**：支持 SMTP 推送摘要及 IMAP 邮件指令订阅/退订。
- **分阶段流水线快照（`RunStore`）**：通过 `/api/v1/runs` 检查每次运行的 `raw` / `scored` / `filtered` / `enriched` / `rendered` 阶段产物。

---

## 技术栈

| 层级 | 技术 |
|---|---|
| Web 框架 | FastAPI + Uvicorn (Python 3.11+) |
| 数据与队列 | Redis 7（可靠队列、订阅持久化、历史、RAG 缓存） |
| 调度 | APScheduler (`AsyncIOScheduler`) + `croniter` |
| LLM 推理 | 任意 OpenAI 兼容 API（Ollama / Basalt / OpenAI / DeepSeek 等，支持双模型分层） |
| 音频转录 | `faster-whisper`（推荐 `distil-large-v3` 或 `medium`，支持 CPU / CUDA） |
| 检索增强 | 向量 Embedding + 纯 Python BM25 混合检索 |
| 推送与长文 | Telegram Bot API + Telegraph API + 多平台 Webhook + SMTP/IMAP |
| 协议暴露 | 原生 MCP Server（`stdio` / `sse` / `streamable-http`） |
| 容器部署 | 独立多阶段 Docker + Docker Compose（零宿主机/WSL 依赖） |

---

## 快速开始

### 方式一：独立 Docker Compose 部署（推荐，零环境依赖）

整个栈包含独立的 `app` 容器与独立的 `redis:7-alpine` 容器，完全不依赖宿主机或 WSL 中的 Redis 与 Python 环境。

```bash
git clone https://github.com/conquer1the2world3/WenDao.git
cd WenDao
cp .env.example .env
# 编辑 .env，填入你的 LLM API、Telegram Bot Token、Chat ID 与 API_KEYS
```

构建并启动：

```bash
docker compose up -d --build
```

验证服务状态：

```bash
curl http://127.0.0.1:8000/api/v1/health/
```

- API 文档：`http://127.0.0.1:8000/docs`
- 预设目录：`http://127.0.0.1:8000/api/v1/subscriptions/presets`

#### 常用独立容器变体

```bash
# 使用自定义宿主机端口做隔离验证（不占用 8000 端口）
APP_PORT=18000 docker compose -p wendao-verify up -d --build
curl http://127.0.0.1:18000/api/v1/health/
docker compose -p wendao-verify down -v

# 如宿主机具备 NVIDIA Container Toolkit，启用 GPU 加速音频转录
docker compose -f docker-compose.yml -f docker-compose.gpu.yml up -d --build

# 同时启动可选 Grafana 监控面板（默认 3001 端口）
docker compose --profile monitoring up -d
```

> **提示**：如果 LLM 服务（如 Ollama）或代理运行在宿主机本地，请在容器的 `.env` 中将 `localhost` / `127.0.0.1` 替换为 `host.docker.internal`（参见 `.env.docker` 示例）。

---

### 方式二：本地 / WSL 直接运行

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env
# 确保本地 Redis 已启动（默认 localhost:6379）
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

### 启动原生 MCP 服务器

因 `mcp>=1.0.0` 要求较高版本 `pydantic`，建议使用独立虚拟环境安装 MCP 依赖，避免与主服务 `pydantic==2.5.0` 冲突：

```bash
python3 -m venv .venv-mcp
source .venv-mcp/bin/activate
pip install -r requirements-mcp.txt

SUBSCRIPTION_ASSISTANT_BASE_URL=http://127.0.0.1:8000 \
python -m app.mcp
```

完整客户端配置示例见 [app/mcp/README.md](app/mcp/README.md)。

---

## 核心配置变量

完整清单见 [`.env.example`](.env.example)：

| 变量 | 说明 | 默认值 |
|---|---|---|
| `OPENAI_API_KEY` / `OPENAI_BASE_URL` / `OPENAI_MODEL` | 主 LLM（及回退端点）配置 | `http://localhost:11434/v1/` |
| `SCORING_BASE_URL` / `SCORING_MODEL` / `SCORING_THINK` | Pass-1 轻量评分模型（可选） | 回退主模型 |
| `ENRICH_BASE_URL` / `ENRICH_MODEL` / `ENRICH_MAX_CONTEXT_CHARS` | Pass-2 深度富化模型（可选） | 回退主模型 |
| `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` | Telegram 推送与 Bot 控制 | — |
| `TELEGRAM_ALLOWED_CHAT_IDS` | 允许操作 Bot 的 Chat ID 白名单 | 留空默认仅 `TELEGRAM_CHAT_ID` |
| `API_KEYS` | API 认证密钥列表（JSON 数组或逗号分隔） | `[]` |
| `REDIS_HOST` / `REDIS_PORT` | Redis 连接地址（Compose 中自动设为 `redis:6379`） | `localhost` / `6379` |
| `RSSHUB_BASE_URL` | RSSHub 实例地址（用于短路由拼接） | `https://rsshub.app` |
| `FOLO_TOKEN` | Folo 会话 Token（可选） | — |
| `WHISPER_MODEL_SIZE` / `WHISPER_DEVICE` | 音频转录模型与设备 | `large-v3`（推荐 `distil-large-v3`） |
| `TG_IMAGE_PROXY_TEMPLATE` | Telegraph 中 `cdn*.telesco.pe` 图片缓存代理模板 | `https://wsrv.nl/?url={url}&maxage=31d` |
| `PROXY_URL` | 出站 HTTP(S) 代理（支持代理感知的 SSRF 校验） | 留空直连 |

---

## 主要 API 端点

| 端点 | 方法 | 说明 | 认证 |
|---|---|---|---|
| `/api/v1/subscriptions/` | `GET` / `POST` | 分页查询 / 创建订阅 | 写操作需 Key |
| `/api/v1/subscriptions/presets` | `GET` | 列出或按中英文兴趣词推荐精选预设 | 否 |
| `/api/v1/subscriptions/from-preset` | `POST` | 一键从预设创建订阅（支持参数覆盖） | 是 |
| `/api/v1/subscriptions/{id}` | `GET` / `PUT` / `DELETE` | 详情 / 热更新配置（自动同步 Cron）/ 删除 | 写操作需 Key |
| `/api/v1/subscriptions/{id}/trigger` | `POST` | 立即触发一次抓取与推送 | 是 |
| `/api/v1/subscriptions/{id}/retry` | `POST` | 重置重试次数并重新入队 | 是 |
| `/api/v1/history/` & `/{id}` | `GET` | 查询推送历史与 Telegraph 链接 | 是 |
| `/api/v1/rag/query` / `status` / `rebuild` | `POST` / `GET` | RAG 语义问答、索引状态与重建 | 是 |
| `/api/v1/runs/` & `/{run_id}/stage/{stage}` | `GET` | 检查分阶段处理产物（调试/回放） | 是 |
| `/api/v1/lingowhale/credentials` | `POST` | 动态更新语鲸凭证（无需重启） | 是 |
| `/api/v1/health/` & `/detailed` & `/liveness` | `GET` | 健康检查、AI Token 用量统计与探针 | 否 |

---

## 运行测试

所有外部网络与 Redis 调用均已 mock，无需启动 Redis 即可运行全量 240+ 测试：

```bash
python3 -m pytest tests/ -v
```

---

## 许可证

本项目采用 **Apache License 2.0** 开源，详见 [LICENSE](LICENSE)。
