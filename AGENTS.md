# AGENTS.md

## Project

AI自动化订阅助手 — FastAPI + Redis + Ollama subscription manager.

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
- **AI backend**: Ollama serving `deepseek-r1:14b` at `http://host.docker.internal:11434/v1/`.
  - Calls go through `AIService.call_openai_api()` → `AsyncOpenAI` with custom `base_url`.
  - Has a fallback `_call_ollama_generate()` that calls Ollama's `/api/generate` endpoint directly.
  - Handles `thinking` field for reasoning models (deepseek-r1 outputs reasoning in a separate field).
  - 8 style presets in `STYLE_PRESETS` — 4 zh + 4 en (concise/normal/detailed/humorous). Each has `prompt`, `temperature`, `max_tokens`.
- **Worker mode** (`WORKER_MODE=true`) is declared in docker-compose but `app.worker` module does not exist. Only the inline scheduler works.
- **Telegram integration**: Polling service (`TelegramPolling`) handles inline button callbacks (change_style, show_images). Runs as asyncio task inside the app.
- **Telegraph**: Pages auto-created for each notification to host collated content.

## API

- Prefix: `/api/v1/`
- Docs: `/docs` (Swagger), `/redoc` (ReDoc)
- Routes: subscriptions CRUD, webhooks, health (detailed/readiness/liveness/metrics)

## Config (.env)

| Var | Default | Note |
|-----|---------|------|
| `OPENAI_API_KEY` | `ollama` | Required, but mocked in tests |
| `OPENAI_BASE_URL` | `http://host.docker.internal:11434/v1/` | Ollama endpoint |
| `OPENAI_MODEL` | `deepseek-r1:14b` | Local Ollama model |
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
