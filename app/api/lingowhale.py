from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from app.api.auth import require_api_key
from app.services.content_fetcher import set_lingowhale_credentials

router = APIRouter()


class LingowhaleCredentialsRequest(BaseModel):
    token: Optional[str] = Field(None, description="access-token JWT (14 天有效)")
    auth_token: Optional[str] = Field(None, description="auth-token JWT (30 天有效, 留空默认与 token 相同)")
    b_id: Optional[str] = Field(None, description="浏览器 ID (必须稳定不变, F12 复制)")
    user_id: Optional[str] = Field(None, description="user_id (留空则从 token JWT.Uid 自动解析)")
    guest_id: Optional[str] = Field(None, description="浏览器 guest-id (F12 Network 请求头, 语鲸服务端用它做辅助设备验证)")
    trace_id: Optional[str] = Field(None, description="浏览器 trace-id (可选, 请求头 trace-id)")
    persist: bool = Field(False, description="True 时写入 .env (重启仍生效)")


@router.post("/credentials", dependencies=[Depends(require_api_key)])
async def set_credentials(body: LingowhaleCredentialsRequest):
    """动态更新语鲸凭证 (无需重启服务)

    至少传 token 或 b_id 之一, 否则返回 400.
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
        "hint": "更新已生效, 立即可触发 lingowhale 订阅或调用 /api/v1/lingowhale/test_fetch 验证",
    }
