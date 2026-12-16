# ==============================================================================
# WenDao (AI Subscription Assistant) - Standalone Multi-Stage Dockerfile
# 独立容器镜像，不依赖宿主机/WSL 环境，支持任意 Linux/macOS/Windows Docker 宿主
# ==============================================================================

# 阶段 1：构建依赖虚拟环境
FROM python:3.11-slim AS builder

ARG PIP_INDEX_URL=""

WORKDIR /app

COPY requirements.txt .

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

RUN if [ -n "$PIP_INDEX_URL" ]; then \
        pip install --no-cache-dir --upgrade pip -i "$PIP_INDEX_URL" && \
        pip install --no-cache-dir -r requirements.txt -i "$PIP_INDEX_URL"; \
    else \
        pip install --no-cache-dir --upgrade pip && \
        pip install --no-cache-dir -r requirements.txt; \
    fi

# 阶段 2：轻量运行时镜像（与 builder 同为 python:3.11-slim，零外部 apt 依赖，faster-whisper 自带 PyAV）
FROM python:3.11-slim AS runtime

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/opt/venv/bin:$PATH"

RUN groupadd -r appuser && useradd -r -g appuser -m appuser

WORKDIR /app

COPY --from=builder /opt/venv /opt/venv
COPY --chown=appuser:appuser app/ ./app/
COPY --chown=appuser:appuser profiles/ ./profiles/

RUN mkdir -p /app/logs /app/data && \
    chown -R appuser:appuser /app

USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=10s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health/liveness', timeout=5)" || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
