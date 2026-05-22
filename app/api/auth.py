from fastapi import HTTPException, status, Request
from app.core.config import settings


async def require_api_key(request: Request) -> None:
    """验证API Key的依赖注入"""
    if not settings.API_KEYS:
        return
    key = request.headers.get(settings.API_KEY_HEADER)
    if not key or key not in settings.API_KEYS:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid API key",
        )
