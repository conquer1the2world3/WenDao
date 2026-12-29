"""交互式配置语鲸凭证

Usage:
    python -m app.scripts.setup_lingowhale
    python -m app.scripts.setup_lingowhale --token eyJ... --b-id xxx --persist
    python -m app.scripts.setup_lingowhale --reset
"""
import argparse
import asyncio
import getpass
import sys
from typing import Optional

from app.core.config import settings
from app.services.content_fetcher import (
    set_lingowhale_credentials,
    fetch_lingowhale_daily_all,
)


def _prompt(label: str, current: str = "", secret: bool = False) -> str:
    suffix = f" [当前: ...{current[-6:]}]" if current else ""
    prompt = f"  {label}{suffix}: "
    if secret:
        val = getpass.getpass(prompt)
    else:
        val = input(prompt)
    return val.strip()


def _run_test_fetch() -> dict:
    return asyncio.run(fetch_lingowhale_daily_all(page_size=2, max_pages=1))


def interactive_setup(persist: bool, reset: bool) -> int:
    print("=" * 60)
    print("  语鲸凭证交互式配置")
    print("=" * 60)
    if reset:
        settings.LINGOWHALE_TOKEN = ""
        settings.LINGOWHALE_AUTH_TOKEN = ""
        settings.LINGOWHALE_B_ID = ""
        settings.LINGOWHALE_USER_ID = ""
        if persist:
            from app.services.content_fetcher import _persist_credentials_to_env
            _persist_credentials_to_env({
                "LINGOWHALE_TOKEN": "", "LINGOWHALE_AUTH_TOKEN": "",
                "LINGOWHALE_B_ID": "", "LINGOWHALE_USER_ID": "",
            })
        print("✓ 已清空所有 LINGOWHALE_* 配置" + (" 并写入 .env" if persist else ""))
        return 0

    print("\n浏览器登录 lingowhale.com → F12 → Network → 任意 /lingowhale_daily/list 请求")
    print("复制 Request Headers 里的 access-token / auth-token / b-id 粘贴到下面\n")

    token = _prompt("access-token (JWT, 必填)", settings.LINGOWHALE_TOKEN, secret=True)
    if not token:
        print("\n✗ access-token 必填, 退出")
        return 1
    auth_token = _prompt("auth-token (JWT, 留空同 access-token)", settings.LINGOWHALE_AUTH_TOKEN or settings.LINGOWHALE_TOKEN, secret=True)
    b_id = _prompt("b-id (32-hex, 必填且必须稳定)", settings.LINGOWHALE_B_ID)
    if not b_id:
        print("\n✗ b-id 必填, 退出")
        return 1
    user_id = _prompt(f"user_id (留空从 JWT 自动解析, 当前: {settings.LINGOWHALE_USER_ID})", settings.LINGOWHALE_USER_ID)

    result = set_lingowhale_credentials(
        token=token or None,
        auth_token=auth_token or None,
        b_id=b_id or None,
        user_id=user_id or None,
        persist=persist,
    )
    if not result.get("success"):
        print(f"\n✗ 配置失败: {result.get('error')}")
        return 2

    print("\n✓ 凭证已生效 (动态, 立即可用)")
    for k, v in result.get("updated", {}).items():
        print(f"  {k} = {v}")
    if persist:
        print("✓ 已写入 .env (重启后仍生效)")

    print("\n正在用新凭证拉取一次日报验证...")
    test = _run_test_fetch()
    if test.get("success"):
        print(f"✓ 验证成功: 拉到 {test.get('count', 0)} 条日报 (分 {test.get('pages_fetched', 0)} 页), "
              f"subscribe_count={test.get('subscribe_count', 0)}")
        return 0
    print(f"✗ 验证失败: {test.get('error', '未知错误')}")
    print("  可能原因: token 已过期 / b-id 不稳定 / 网络问题")
    return 3


def main() -> int:
    parser = argparse.ArgumentParser(description="语鲸凭证配置 (交互式 / 命令行)")
    parser.add_argument("--token", help="access-token JWT")
    parser.add_argument("--auth-token", dest="auth_token", help="auth-token JWT")
    parser.add_argument("--b-id", dest="b_id", help="浏览器 ID")
    parser.add_argument("--user-id", dest="user_id", help="user_id (留空自动解析)")
    parser.add_argument("--persist", action="store_true", help="写入 .env (重启后仍生效)")
    parser.add_argument("--refresh", action="store_true", help="使用当前 auth-token 调用官方接口自动续期")
    parser.add_argument("--reset", action="store_true", help="清空所有 LINGOWHALE_* 配置")
    args = parser.parse_args()

    if args.refresh:
        from app.services.content_fetcher import refresh_lingowhale_tokens
        res = asyncio.run(refresh_lingowhale_tokens(persist=args.persist, force=True))
        if not res.get("success"):
            print(f"✗ 自动续期失败: {res.get('error')}")
            return 2
        print("✓ 语鲸凭证自动续期成功" + (" 并写入 .env" if res.get("persisted") else ""))
        for k, v in (res.get("updated") or {}).items():
            print(f"  {k} = {v}")
        return 0

    if any([args.token, args.auth_token, args.b_id, args.user_id]) or args.reset:
        if args.reset:
            return interactive_setup(persist=args.persist, reset=True)
        result = set_lingowhale_credentials(
            token=args.token,
            auth_token=args.auth_token,
            b_id=args.b_id,
            user_id=args.user_id,
            persist=args.persist,
        )
        if not result.get("success"):
            print(f"✗ 失败: {result.get('error')}")
            return 2
        print("✓ 凭证已生效")
        for k, v in result.get("updated", {}).items():
            print(f"  {k} = {v}")
        if args.persist:
            print("✓ 已写入 .env")
        return 0

    return interactive_setup(persist=args.persist, reset=False)


if __name__ == "__main__":
    sys.exit(main())
