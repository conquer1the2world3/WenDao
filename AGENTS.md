# AGENTS.md

## Project

AI自动化订阅助手 — FastAPI + Redis + OpenAI subscription manager.

## Commands

```bash
cp .env.example .env          # required before first run
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000   # dev
docker-compose up -d           # full stack (redis + app + optional worker + grafana)
pytest tests/ -v               # all tests (no coverage config)
pytest tests/test_subscriptions.py -v  # single file
black . && isort .             # formatting (no config files exist)
```

## Architecture

- **Entrypoint**: `app.main:app` — FastAPI with `lifespan` handler that connects Redis + starts APScheduler.
- **No database** — subscriptions live in an in-memory dict (`_subscriptions_store`). Redis holds queues (`subscription_queue`, `notification_queue`), status keys, and retry counts.
- **Scheduler** runs inline inside the app process via APScheduler `AsyncIOScheduler`. Checks queue every `SCHEDULER_INTERVAL_MINUTES` (default 5 min), sends notifications every 1 min.
- **Worker mode** (`WORKER_MODE=true`) is referenced in docker-compose but `app.worker` module does **not exist** yet. Only the inline scheduler is functional.
- **Config**: pydantic-settings reads from `.env` — API keys, Redis host/port, scheduler interval.
- **OpenAI** calls go through `AIService.call_openai_api()` (uses `AsyncOpenAI` with configurable `base_url` — defaults to `https://api.openai.com/v1`).

## API prefix

All routes under `/api/v1/`. Docs at `/docs` (Swagger) and `/redoc` (ReDoc).

## Testing quirks

- Tests mock `app.api.subscriptions.redis_client.enqueue_subscription` and other Redis calls.
- `test_create_subscription` and some other tests are marked `@pytest.mark.asyncio` — requires `pytest-asyncio`.
- No integration tests requiring actual Redis — all Redis is mocked.

## Config

| Env var | Default | Notes |
|---|---|---|
| `OPENAI_API_KEY` | `""` | Required for real AI calls, mocked in tests |
| `OPENAI_BASE_URL` | `https://api.openai.com/v1` | Set for local/ollama |
| `REDIS_HOST` | `localhost` | |
| `REDIS_PORT` | `6379` | |
| `SCHEDULER_INTERVAL_MINUTES` | `5` | |
| `DEBUG` | `true` | Enables `--reload` in dev mode |

## Known gaps

- No `pyproject.toml` or `setup.cfg` — deps in `requirements.txt` only.
- No CI/CD workflows exist.
- Worker module (`app.worker`) is declared in docker-compose but unimplemented.
- No pre-commit config.
