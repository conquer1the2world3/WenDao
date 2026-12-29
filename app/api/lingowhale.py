from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from app.api.auth import require_api_key
from app.core.config import settings
from app.services.content_fetcher import (
    check_lingowhale_token_expiration,
    refresh_lingowhale_tokens,
    set_lingowhale_credentials,
)

router = APIRouter()


class LingowhaleCredentialsRequest(BaseModel):
    token: Optional[str] = Field(None, description="access-token JWT (14 天有效)")
    auth_token: Optional[str] = Field(None, description="auth-token JWT (30 天有效, 留空默认与 token 相同)")
    b_id: Optional[str] = Field(None, description="浏览器 ID (自动续期时也会同步更新)")
    user_id: Optional[str] = Field(None, description="user_id (留空则从 token JWT.Uid 自动解析)")
    guest_id: Optional[str] = Field(None, description="浏览器 guest-id (F12 Network 请求头, 语鲸服务端用它做辅助设备验证)")
    trace_id: Optional[str] = Field(None, description="浏览器 trace-id (可选, 请求头 trace-id)")
    persist: bool = Field(False, description="True 时写入 .env (重启仍生效)")


class LingowhaleRefreshRequest(BaseModel):
    persist: bool = Field(True, description="True 时写入 .env (重启仍生效)")
    force: bool = Field(False, description="True 时即使未临期也强制向官方接口续期")


@router.get("/status", dependencies=[Depends(require_api_key)])
async def get_status():
    """查看语鲸 Token 状态与自动续期就绪情况（不返回明文密钥）"""
    exp = check_lingowhale_token_expiration()
    return {
        "success": True,
        "b_id_configured": bool(settings.LINGOWHALE_B_ID),
        "user_id_configured": bool(settings.LINGOWHALE_USER_ID),
        "refresh_threshold_days": settings.LINGOWHALE_REFRESH_THRESHOLD_DAYS,
        **exp,
    }


@router.post("/refresh", dependencies=[Depends(require_api_key)])
async def refresh_credentials(body: Optional[LingowhaleRefreshRequest] = None):
    """调用语鲸官方 Passport 接口续期 access-token / auth-token / b-id"""
    req = body or LingowhaleRefreshRequest()
    result = await refresh_lingowhale_tokens(persist=req.persist, force=req.force)
    if not result.get("success"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=result.get("error", "续期失败"),
        )
    return result


@router.post("/credentials", dependencies=[Depends(require_api_key)])
async def set_credentials(body: LingowhaleCredentialsRequest):
    """动态更新语鲸凭证 (无需重启服务)

    至少传 token / auth_token / b_id / guest_id 之一, 否则返回 400.
    """
    if body.token is None and body.b_id is None and body.auth_token is None and body.guest_id is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="至少传 token / auth_token / b_id / guest_id 之一",
        )
    result = set_lingowhale_credentials(
        token=body.token,
        auth_token=body.auth_token,
        b_id=body.b_id,
        user_id=body.user_id,
        guest_id=body.guest_id,
        trace_id=body.trace_id,
        persist=body.persist,
    )
    if not result.get("success"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=result.get("error", "更新失败"),
        )
    return {
        "success": True,
        "updated": result.get("updated", {}),
        "persisted": body.persist,
        "hint": "更新已生效, 立即可触发 lingowhale 订阅或调用 /api/v1/lingowhale/status 验证",
    }
