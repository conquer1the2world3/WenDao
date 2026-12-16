# AGENTS.md

## Project

AI自动化订阅助手 — FastAPI + Redis + Ollama subscription manager.

## Session 0: First Action — Check Server Status

**无论用户说什么，第一件事：检查 `localhost:8000` 是否活着。**

```bash
curl -s --max-time 3 http://localhost:8000/api/v1/health/
systemctl is-active ai-subscription
```

如果挂了 → 先 `sudo systemctl start ai-subscription` 再排查其它问题。

## 服务由 systemd 托管（2026-12-02 起）

应用不再是前台 `nohup uvicorn` 进程，而是 systemd 服务 `/etc/systemd/system/ai-subscription.service`
（`User=vps_zfsilll`，`WorkingDirectory=/mnt/e/ai-subscription-assistant`，`Restart=always`，`RestartSec=10`）。

**开机自动拉起的完整链路**（四环，缺一不可）：

```
Windows 登录
 └─ 启动文件夹 WSL-KeepAlive.vbs        # wsl.exe -d Debian -u root -- sleep 2147483647
     └─ .wslconfig: systemd=true        # systemd 作为 PID 1
         ├─ redis-server.service        # enabled，ai-subscription 通过 Requires/After 依赖它
         ├─ opencode-web.service        # enabled
         └─ ai-subscription.service     # enabled
```

**为什么必须单 worker**：`TelegramPolling` 长轮询和 APScheduler 都是进程内单例，`--workers > 1` 会导致同一通知重复推送。unit 里因此不带 `--workers`，也不要加 `--reload`（开发模式，配合 systemd 会反复重启）。

### 日常命令

```bash
sudo systemctl restart ai-subscription    # 改完代码后重启（等价于原来的 kill + nohup）
sudo systemctl status ai-subscription
journalctl -u ai-subscription -f           # 实时日志（替代 /tmp/uvicorn.log）
journalctl -u ai-subscription --since "10 min ago" -p warning
```

### ⚠️ 不要再用旧的 kill+nohup 组合

原来 AGENTS.md 里的 `kill $(ss -tlnp | grep ':8000 ' ...)` + `nohup uvicorn ...` 现在会和 systemd 打架：
systemd 认为进程异常退出 → 10 秒后自动拉起一个新实例 → 与手动启动的进程抢占 8000 端口。
**结果就是 AGENTS.md 里记录的"端口冲突死法"自己制造出来。** 一律走 `systemctl restart`。

### 启动耗时

- `TimeoutStartSec=180`：首次启动或 embedding 维度变化时，RAG 索引重建需 ~40–60 秒（`EMBEDDING_MODEL` 默认 `qwen3-embedding:8b`，`EMBEDDING_DIM` 默认 4096）。
- 重启后请 `sleep 70` 再打健康检查；Redis 已缓存同维度 embedding 时则瞬时完成。
- Ollama 在 Windows 侧由启动文件夹的 `Ollama.lnk` 拉起，与 WSL 启动存在竞态。若日志出现 AI 调用失败，先确认 `curl -s http://localhost:11434/api/tags` 可达。

## Diagnostics: Proxy / Network Issues (2026-06-08)

### Context
- `.env` has `PROXY_URL=http://127.0.0.1:10808` (local proxy, Clash/v2ray/sing-box mixed port)
- System env also has `HTTP_PROXY=http://127.0.0.1:10808` and `HTTPS_PROXY=http://127.0.0.1:10808`
- `NO_PROXY` includes `localhost`, `127.*`, etc. — urllib bypasses proxy for localhost/Ollama correctly
- aiohttp 3.9.1 is used for all Telegram API calls

### Root Causes Found

#### 1. aiohttp 3.9.1 代理连接池回收问题
- `telegram_polling.py` 使用长生命周期 session，每次请求传 `proxy=settings.PROXY_URL`
- aiohttp 3.9.1 **不支持 session 级别设置 proxy**（Test 3 确认：`ClientSession(proxy=...)` 报 `TypeError`）
- Per-request `proxy=` 在内部创建临时 `ProxyConnector` 包装 session 的 connector
- CONNECT 隧道 TCP 连接被放回连接池后，代理空闲回收 → 下个请求拿到过期连接 → 抛 `ClientConnectionError`
- **表现**：日志每隔一阵打印 "Telegram轮询异常"。
- **修复**：所有通过代理的 `ClientSession` 使用 `TCPConnector(force_close=True)`，每次请求新建 TCP 连接，避免连接池回收问题。

#### 2. 错误处理把瞬断绝错误当"代理挂了"
- 原 `_poll_loop` 把所有异常一视同仁打 WARNING + 关闭 session 重建
- 代理空闲断开 idel CONNECT 隧道是正常行为，但每次断开都 WARNING
- **修复**：区分 `asyncio.TimeoutError`（长轮询超时，DEBUG 静默）、`ClientConnectionError`（连接断开，DEBUG 不刷屏）、其他异常（WARNING）

#### 3. 端口冲突导致进程崩溃
- 重启时旧进程未完全退出，新 uvicorn 报 `[Errno 98] address already in use`
- 新进程初始化成功（Redis/Scheduler/Telegram polling 都启动了），但绑定端口失败后 shutdown
- 旧进程仍在运行，但用户可能误以为"无响应"
- **修复**：重启前先 `fuser -k 8000/tcp` 确保端口干净

#### 4. `aiohttp/connector.py:909` RuntimeWarning
```
RuntimeWarning: An HTTPS request is being sent through an HTTPS proxy.
This support for TLS in TLS is known to be disabled in the stdlib asyncio (Python <3.11).
```
- Python 3.11.2 应支持 TLS-in-TLS，此警告来自 aiohttp 的保守检查
- 不影响功能，但指示代理通过 CONNECT 隧道转发 HTTPS 流量
- 如果未来升级 aiohttp 或 Python 版本，需验证此警告是否消失

### Changed Files Summary

| File | Change |
|------|--------|
| `app/services/telegram_polling.py` | 新增 `_create_session()` 方法返回 `TCPConnector(force_close=True)` 的 session；`_poll_loop` 按错误类型分级日志 |
| `app/services/notification_service.py` | `_call_telegram_api()` 和 `_edit_message_keyboard()` 使用 `TCPConnector(force_close=True)` |

### Key Commands for Diagnostics

```bash
# Check server status
curl -s http://localhost:8000/api/v1/health/ | python3 -m json.tool

# Check Python version and proxy env
python3 --version && echo "HTTP_PROXY=$HTTP_PROXY" && echo "NO_PROXY=$NO_PROXY"

# Test proxy connectivity
python3 -c "import aiohttp,asyncio; asyncio.run(aiohttp.ClientSession().__aenter__().get('https://api.telegram.org/bot<TOKEN>/getMe', proxy='http://127.0.0.1:10808').__aenter__().json())"

# List all proxy usage in code
grep -rn "PROXY_URL\|proxy=" app/ --include="*.py" | grep -v __pycache__ | grep -v ".pyc"

# Check aiohttp version
python3 -c "import aiohttp; print(aiohttp.__version__)"
```

### References
- [aiohttp proxy support docs](https://docs.aiohttp.org/en/stable/client_advanced.html#proxy-support)
- [Python TLS-in-TLS issue](https://bugs.python.org/issue37179)
- [aiohttp connector.py:909 warning source](https://github.com/aio-libs/aiohttp/blob/v3.9.1/aiohttp/connector.py#L909)

## Quick start

```bash
cp .env.example .env          # required before first run
pip install -r requirements.txt
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000   # dev
```

## Docker

```bash
docker-compose up -d    # full stack: redis (port 6380) + app + optional grafana
```

## Tests

```bash
python3 -m pytest tests/ -v                     # all tests
python3 -m pytest tests/test_display.py -v       # display/polling tests
python3 -m pytest tests/test_subscriptions.py -v # subscription CRUD tests
```

- All Redis calls are mocked — no Redis needed for tests.
- `pytest-asyncio` required for async tests (`@pytest.mark.asyncio`).
- `conftest.py` provides `anyio_backend` fixture only.
- Test pattern: `patch("app.api.subscriptions.redis_client.xxx", new_callable=AsyncMock)`.

## Architecture

- **Entrypoint**: `app/main.py` — FastAPI with `lifespan` handler that connects Redis + starts APScheduler.
- **No SQL database**. Subscriptions in in-memory dict (`_subscriptions_store` in `app/api/subscriptions.py`). Redis holds queues (`subscription_queue`, `notification_queue`), status keys, retry counts, and history.
- **Scheduler**: APScheduler `AsyncIOScheduler` runs inline. Checks queue every `SCHEDULER_INTERVAL_MINUTES` (default 5 min). Sends notifications every 1 min.
- **AI backend**: Ollama serving `qwen3.5:9b` (configured via `OPENAI_MODEL`) at `http://localhost:11434/v1/`.
  - Calls go through `AIService.call_openai_api()` → `AsyncOpenAI` with custom `base_url`.
  - Has a fallback `_call_ollama_generate()` that calls Ollama's `/api/generate` endpoint directly (`OLLAMA_THINK=false` forces `think=false`).
  - Handles `thinking` field for reasoning models (qwen3.5 outputs reasoning in a separate field).
  - **No model names are hardcoded**: chat model from `OPENAI_MODEL`, embedding model from `EMBEDDING_MODEL` / `EMBEDDING_DIM`. Changing the embedding model requires updating both vars; a dimension mismatch triggers automatic index rebuild.
  - 8 style presets in `STYLE_PRESETS` — 4 zh + 4 en (concise/normal/detailed/humorous). Each has `prompt`, `temperature`, `max_tokens`.
- **Worker mode** (`WORKER_MODE=true`) is declared in docker-compose but `app.worker` module does not exist. Only the inline scheduler works.
- **Telegram integration**: Polling service (`TelegramPolling`) handles:
  - Inline button callbacks: `change_style`, `show_images`, `unread`, pagination
  - Slash commands: `/subscribe` (5-step interactive flow), `/list`, `/status`, `/help`
  - `/subscribe` type map (数字快捷 1-7 + 全名）：`1=news, 2=folo, 3=weather, 4=stock, 5=reminder, 6=custom, 7=rss`；`lingowhale` 经 news→source=lingowhale_daily 或独立别名进入
  - `ask_lingowhale_limit` step (after notification method, before create) — input 0-30 where 0=all history
  - `_create_subscription` injects default `config = {"lingowhale_limit": N, "include_detail": True}` for lingowhale
  - `TYPE_DISPLAY` class constant for /list + /status friendly names (English types stay raw for API traceability; `lingowhale → 语鲸日报`)
  - Runs as asyncio task inside the app.
- **Telegraph**: Pages auto-created for each notification to host collated content.
- **Lingowhale (语鲸) integration**: Per-day digests via `app/services/content_fetcher.py`:
  - Three auth headers: `access-token` + `auth-token` (both JWT, both required) + `b-id` (32-hex stable browser fingerprint, random fails 10010)
  - `fetch_lingowhale_daily_all()` auto-paginates all pages via cursor
  - `_flatten_lingowhale_detail_to_summary()` flattens detail `blocks`/`columnar_blocks`/`rec_reason` into AI-readable text — **mandatory** because list `summary` is only a 25-char blurb
  - Config keys: `lingowhale_limit` (0=all), `lingowhale_max_pages` (50), `lingowhale_detail_max` (0=all), `lingowhale_page_size` (20), `include_detail` (default True)
  - Dynamic credentials via `set_lingowhale_credentials()` (runtime) + `POST /api/v1/lingowhale/credentials` (API) + `app/scripts/setup_lingowhale.py` (CLI)

## API

- Prefix: `/api/v1/`
- Docs: `/docs` (Swagger), `/redoc` (ReDoc)
- Routes: subscriptions CRUD, webhooks, health (detailed/readiness/liveness/metrics)

## Config (.env)

| Var | Default | Note |
|-----|---------|------|
| `OPENAI_API_KEY` | `ollama` | Required, but mocked in tests |
| `OPENAI_BASE_URL` | `http://host.docker.internal:11434/v1/` | Ollama endpoint |
| `OPENAI_MODEL` | `qwen3.5:9b` | Local Ollama chat model (`.env` overrides) |
| `OLLAMA_THINK` | `true` | `false` → native `/api/generate` with `think=false` |
| `EMBEDDING_MODEL` | `qwen3-embedding:8b` | RAG embedding model |
| `EMBEDDING_DIM` | `4096` | Must match `EMBEDDING_MODEL`; mismatch rebuilds index |
| `REDIS_HOST` | `localhost` | |
| `REDIS_PORT` | `6379` | Docker uses 6380 host-side |
| `TELEGRAM_BOT_TOKEN` | — | Required for Telegram push |
| `TELEGRAM_CHAT_ID` | — | Target chat for notifications |
| `SCHEDULER_INTERVAL_MINUTES` | `5` | |
| `API_KEYS` | `[]` | Key auth for API endpoints |
| `API_KEY_HEADER` | `X-API-Key` | |

Full list in `.env.example`.

## Known gaps

- No `pyproject.toml` / `setup.cfg` / `Makefile` — deps in `requirements.txt` only.
- No CI/CD workflows.
- `app.worker` module unimplemented (declared in docker-compose but does not exist).
- No pre-commit hooks.
- No coverage config.
- Ollama fallback (`_call_ollama_generate`) uses raw `urllib` + `asyncio.get_event_loop().run_in_executor` — not ideal but functional.
- `AIService._get_model_for_type()` / `_get_fallback_model()` were removed (dead code). Model selection is config-only (`OPENAI_MODEL` / `EMBEDDING_MODEL`); `tests/test_ai_service.py::TestModelSelection` guards against hardcoded names.
