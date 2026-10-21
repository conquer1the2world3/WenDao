"""RSSBot 订阅迁移到本系统（rss 类型）

RSS-to-Telegram-Bot 是独立推送的 Bot，没有对外 API，只能迁移订阅数据：
1. 从 RSSBot 导出订阅（OPML 文件；或把 feed 地址逐行存文本文件，支持 `名称 | URL` 格式）
2. 本脚本逐条校验 feed 可达性（走代理，与线上抓取同路径），再调 API 创建 rss 订阅
3. 确认新订阅推送正常后，停掉 RSSBot，避免双份推送

Usage:
    # 先演练（只打印计划，不创建）
    python -m app.scripts.migrate_rssbot --urls /tmp/feeds.txt
    python -m app.scripts.migrate_rssbot --opml /tmp/rssbot_export.opml

    # 真正执行
    python -m app.scripts.migrate_rssbot --urls /tmp/feeds.txt --apply
    python -m app.scripts.migrate_rssbot --opml /tmp/rssbot_export.opml --apply --cron "0 */2 * * *"

    # 单条快速接入
    python -m app.scripts.migrate_rssbot --feed-url https://rsshub.002724.xyz:16666/v2ex/topics/latest --apply
"""
import argparse
import asyncio
import sys
import xml.etree.ElementTree as ET
from typing import List, Tuple
from urllib.parse import urlparse

import httpx

from app.core.config import settings
from app.services.content_fetcher import fetch_rss_feed


def parse_opml(path: str) -> List[Tuple[str, str]]:
    """解析 OPML，返回 [(名称, feed_url)]"""
    tree = ET.parse(path)
    feeds = []
    for outline in tree.getroot().iter("outline"):
        url = (outline.get("xmlUrl") or "").strip()
        if not url:
            continue
        name = (outline.get("title") or outline.get("text") or "").strip()
        if not name:
            try:
                name = urlparse(url).netloc or url
            except Exception:
                name = url
        feeds.append((name, url))
    return feeds


def parse_urls_file(path: str) -> List[Tuple[str, str]]:
    """解析 URL 列表文件：每行一个 URL，或 `名称 | URL`"""
    feeds = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "|" in line:
                name, url = [p.strip() for p in line.split("|", 1)]
            else:
                url, name = line, ""
            if not url.startswith(("http://", "https://")):
                print(f"  跳过非法地址: {line[:80]}")
                continue
            if not name:
                try:
                    name = urlparse(url).netloc or url
                except Exception:
                    name = url
            feeds.append((name, url))
    return feeds


async def verify_feed(url: str, limit: int) -> Tuple[bool, str]:
    """用线上同款抓取路径校验 feed 可达性"""
    result = await fetch_rss_feed(url, limit=1)
    if result.get("success"):
        items = result.get("items", [])
        title = result.get("feed_title") or ""
        return True, f"OK（{title[:30]}，最新：{(items[0].get('title') if items else '')[:40]}）"
    return False, result.get("error", "未知错误")[:120]


async def create_subscription(api_base: str, api_key: str, name: str, url: str,
                               ai_style: str, limit: int, cron: str) -> Tuple[bool, str]:
    body = {
        "name": name[:100],
        "type": "rss",
        "config": {"feed_url": url, "rss_limit": limit},
        "notification_method": "telegram",
        "ai_style": ai_style,
    }
    if cron:
        body["cron_expression"] = cron
    headers = {}
    if api_key:
        headers[settings.API_KEY_HEADER] = api_key
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            resp = await client.post(f"{api_base.rstrip('/')}/api/v1/subscriptions/",
                                     json=body, headers=headers)
    except Exception as e:
        return False, f"API 调用异常: {e}"
    if resp.status_code == 201:
        return True, f"ID={resp.json().get('id')}"
    return False, f"HTTP {resp.status_code}: {resp.text[:150]}"


async def main_async(args) -> int:
    feeds: List[Tuple[str, str]] = []
    if args.feed_url:
        feeds = [(args.name or args.feed_url, args.feed_url)]
    elif args.opml:
        feeds = parse_opml(args.opml)
    elif args.urls:
        feeds = parse_urls_file(args.urls)
    if not feeds:
        print("没有可迁移的订阅（文件为空或格式不对）。")
        return 1

    print(f"共 {len(feeds)} 条，模式：{'正式创建' if args.apply else '演练（不创建）'}")
    api_key = args.api_key or (settings.API_KEYS[0] if settings.API_KEYS else "")
    ok = fail = 0
    for name, url in feeds:
        good, msg = await verify_feed(url, 1)
        print(f"\n• {name}\n  {url}\n  校验: {msg}")
        if not good and not args.skip_verify_fail:
            print("  跳过创建（校验失败，加 --skip-verify-fail 可强制创建）")
            fail += 1
            continue
        if not args.apply:
            print("  演练：跳过创建")
            continue
        success, detail = await create_subscription(
            args.api_base, api_key, name, url, args.ai_style, args.limit, args.cron)
        print(f"  创建: {'成功 ' + detail if success else '失败 ' + detail}")
        ok, fail = ok + success, fail + (not success)
    print(f"\n完成：成功 {ok}，失败/跳过 {fail}")
    if not args.apply:
        print("演练模式未实际创建，加 --apply 正式执行。")
    else:
        print("请用 /list 确认，并逐个 /trigger 验证推送；确认正常后停掉 RSSBot 防双推。")
    return 0


def main() -> None:
    p = argparse.ArgumentParser(description="RSSBot 订阅迁移到 rss 类型")
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--opml", help="RSSBot 导出的 OPML 文件路径")
    src.add_argument("--urls", help="URL 列表文件（每行 URL 或 '名称 | URL'）")
    src.add_argument("--feed-url", help="单条 feed 完整地址")
    p.add_argument("--name", default="", help="配合 --feed-url 指定订阅名")
    p.add_argument("--api-base", default="http://localhost:8000", help="本系统 API 地址")
    p.add_argument("--api-key", default="", help="API Key（默认取 settings.API_KEYS[0]）")
    p.add_argument("--ai-style", default="normal",
                   choices=["concise", "normal", "detailed", "humorous"])
    p.add_argument("--limit", type=int, default=10, help="每轮最多条目（1-50）")
    p.add_argument("--cron", default="", help="定时 cron（如 '0 */2 * * *'，留空则手动触发）")
    p.add_argument("--apply", action="store_true", help="正式创建（默认仅演练）")
    p.add_argument("--skip-verify-fail", action="store_true", help="校验失败也强制创建")
    args = p.parse_args()
    sys.exit(asyncio.run(main_async(args)))


if __name__ == "__main__":
    main()
