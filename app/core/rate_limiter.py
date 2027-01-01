import time
import logging
from collections import defaultdict
from fastapi import Request, status
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

logger = logging.getLogger(__name__)


class RateLimitMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, max_requests: int = 60, window_seconds: int = 60):
        super().__init__(app)
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self.requests: dict = defaultdict(list)

    def _prune_stale_clients(self, window_start: float) -> None:
        stale_ips = [
            ip for ip, timestamps in self.requests.items()
            if not timestamps or timestamps[-1] <= window_start
        ]
        for ip in stale_ips:
            self.requests.pop(ip, None)

    async def dispatch(self, request: Request, call_next):
        # 只对API路由限流
        if not request.url.path.startswith("/api/v1/"):
            return await call_next(request)

        # 健康检查与异步任务状态轮询不限流
        if request.url.path.startswith("/api/v1/health/") or request.url.path.startswith("/api/v1/tasks"):
            return await call_next(request)

        client_ip = request.client.host if request.client else "unknown"
        now = time.time()
        window_start = now - self.window_seconds

        if len(self.requests) > 1000:
            self._prune_stale_clients(window_start)

        active = [t for t in self.requests.get(client_ip, []) if t > window_start]
        if active:
            self.requests[client_ip] = active
        else:
            self.requests.pop(client_ip, None)

        if len(active) >= self.max_requests:
            logger.warning(f"Rate limit exceeded for {client_ip}")
            return JSONResponse(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                content={
                    "detail": f"请求过于频繁，请稍后再试 (每{self.window_seconds}秒最多{self.max_requests}次)"
                },
            )

        self.requests[client_ip].append(now)
        return await call_next(request)
