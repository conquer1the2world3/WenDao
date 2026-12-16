"""Platform-native Webhook payload engine & response error inspector.

Adapted from Horizon's src/services/webhook.py:
- Platforms: generic, feishu / lark (Card JSON 2.0 collapsible_panel), dingtalk, slack, discord
- Template substitution: #{key} and segment-aware #{key?limit=N&split=DELIM}
- 2xx response body business error inspection (Feishu code/StatusCode, DingTalk errcode, Slack ok)
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs

_PLACEHOLDER_RE = re.compile(r"#\{([a-zA-Z0-9_.-]+)(?:\?([^}]+))?\}")


def _truncate_text(text: str, limit: int, split_delim: Optional[str] = None) -> str:
    if limit <= 0 or len(text) <= limit:
        return text
    suffix = "..."
    target = max(1, limit - len(suffix))
    if split_delim:
        delim = split_delim.replace("\\n", "\n")
        parts = text.split(delim)
        acc: List[str] = []
        total = 0
        for part in parts:
            add_len = len(part) + (len(delim) if acc else 0)
            if total + add_len > target:
                break
            acc.append(part)
            total += add_len
        if acc:
            return delim.join(acc) + suffix
    return text[:target] + suffix


def render_webhook_template(template: Any, context: Dict[str, Any]) -> Any:
    """Recursively replace #{key} and #{key?limit=N&split=DELIM} placeholders."""
    if isinstance(template, dict):
        return {k: render_webhook_template(v, context) for k, v in template.items()}
    if isinstance(template, list):
        return [render_webhook_template(item, context) for item in template]
    if not isinstance(template, str):
        return template

    def _replace(match: re.Match) -> str:
        key = match.group(1)
        query = match.group(2)
        val = context.get(key, "")
        text = "" if val is None else str(val)
        if query:
            params = parse_qs(query, keep_blank_values=False)
            limit_raw = (params.get("limit") or [None])[0]
            split_raw = (params.get("split") or [None])[0]
            if limit_raw:
                try:
                    text = _truncate_text(text, int(limit_raw), split_raw)
                except ValueError:
                    pass
        return text

    return _PLACEHOLDER_RE.sub(_replace, template)


def _build_markdown_digest(source: str, ai_summary: str, items: List[Dict[str, Any]], telegraph_url: str = "") -> str:
    lines = [f"### {source}"]
    if ai_summary:
        lines.append("")
        lines.append(ai_summary.strip())
    if items:
        lines.append("")
        for idx, it in enumerate(items[:10], 1):
            title = str(it.get("title") or "").strip()
            url = str(it.get("url") or it.get("link") or "").strip()
            score = it.get("ai_score")
            score_tag = f" [{score}/10]" if score is not None else ""
            if url:
                lines.append(f"{idx}. [{title}]({url}){score_tag}")
            else:
                lines.append(f"{idx}. {title}{score_tag}")
    if telegraph_url:
        lines.append("")
        lines.append(f"[查看完整图文详情]({telegraph_url})")
    return "\n".join(lines)


def _build_feishu_card_v2(
    source: str,
    ai_summary: str,
    items: List[Dict[str, Any]],
    telegraph_url: str = "",
) -> Dict[str, Any]:
    """Build Feishu / Lark Interactive Card JSON 2.0 with collapsible item panels."""
    elements: List[Dict[str, Any]] = []
    if ai_summary:
        elements.append({
            "tag": "markdown",
            "content": _truncate_text(ai_summary.strip(), 3500, "\n"),
        })

    for idx, it in enumerate(items[:12], 1):
        title = str(it.get("title") or f"条目 {idx}").strip()[:120]
        score = it.get("ai_score")
        panel_title = f"{idx}. [{score}/10] {title}" if score is not None else f"{idx}. {title}"

        body_parts: List[str] = []
        blocks = it.get("enriched_blocks") or []
        if blocks:
            for blk in blocks:
                blk_title = blk.get("title") or blk.get("id") or ""
                blk_content = (blk.get("content") or "").strip()
                if blk_content:
                    body_parts.append(f"**{blk_title}**：{blk_content}")
        else:
            summary = str(it.get("ai_item_summary") or it.get("summary") or "").strip()
            if summary:
                body_parts.append(_truncate_text(summary, 600, "\n"))

        url = str(it.get("url") or it.get("link") or "").strip()
        if url:
            body_parts.append(f"[查看原文]({url})")

        elements.append({
            "tag": "collapsible_panel",
            "expanded": idx <= 2,
            "header": {
                "title": {"tag": "plain_text", "content": panel_title},
            },
            "elements": [
                {"tag": "markdown", "content": "\n\n".join(body_parts) or "（无正文详情）"}
            ],
        })

    if telegraph_url:
        elements.append({
            "tag": "markdown",
            "content": f"🔗 [查看 Telegraph 全文详情]({telegraph_url})",
        })

    return {
        "msg_type": "interactive",
        "card": {
            "schema": "2.0",
            "config": {"wide_screen_mode": True},
            "header": {
                "title": {"tag": "plain_text", "content": f"📬 {source}"},
                "template": "blue",
            },
            "body": {"elements": elements},
        },
    }


def format_webhook_payload(
    platform: str,
    notification_data: Dict[str, Any],
    *,
    custom_template: Any = None,
) -> Dict[str, Any]:
    """Build platform-appropriate Webhook JSON body."""
    plat = (platform or "generic").strip().lower()
    sub_data = notification_data.get("data") or {}
    source = str(sub_data.get("source") or "AI订阅助手").strip()
    ai_summary = str(sub_data.get("ai_summary") or sub_data.get("summary") or "").strip()
    items = sub_data.get("items") or []
    telegraph_url = str(sub_data.get("telegraph_url") or "").strip()
    md_text = _build_markdown_digest(source, ai_summary, items, telegraph_url)

    if custom_template is not None:
        ctx = {
            "subscription_id": notification_data.get("subscription_id", ""),
            "title": source,
            "source": source,
            "summary": ai_summary,
            "content": md_text,
            "total": len(items),
            "telegraph_url": telegraph_url,
            "timestamp": notification_data.get("timestamp", ""),
        }
        rendered = render_webhook_template(custom_template, ctx)
        if isinstance(rendered, dict):
            return rendered
        return {"text": str(rendered)}

    if plat in ("feishu", "lark"):
        return _build_feishu_card_v2(source, ai_summary, items, telegraph_url)

    if plat == "dingtalk":
        return {
            "msgtype": "markdown",
            "markdown": {
                "title": source[:60],
                "text": _truncate_text(md_text, 4000, "\n"),
            },
        }

    if plat == "slack":
        blocks: List[Dict[str, Any]] = [
            {"type": "header", "text": {"type": "plain_text", "text": f"📬 {source}"[:150]}},
        ]
        if ai_summary:
            blocks.append({
                "type": "section",
                "text": {"type": "mrkdwn", "text": _truncate_text(ai_summary, 2800, "\n")},
            })
        if items:
            item_lines = []
            for idx, it in enumerate(items[:8], 1):
                t = str(it.get("title") or "").strip()
                u = str(it.get("url") or it.get("link") or "").strip()
                item_lines.append(f"{idx}. <{u}|{t}>" if u else f"{idx}. {t}")
            blocks.append({
                "type": "section",
                "text": {"type": "mrkdwn", "text": _truncate_text("\n".join(item_lines), 2800, "\n")},
            })
        return {"text": f"{source}: {_truncate_text(ai_summary, 200)}", "blocks": blocks}

    if plat == "discord":
        return {
            "content": _truncate_text(md_text, 1950, "\n"),
        }

    # Default generic JSON envelope (backward-compatible)
    return {
        "subscription_id": notification_data.get("subscription_id"),
        "event_type": notification_data.get("type", "notification"),
        "data": sub_data,
        "timestamp": notification_data.get("timestamp"),
        "metadata": notification_data.get("metadata", {}),
    }


def inspect_webhook_response(
    platform: str,
    status_code: int,
    body_text: str,
) -> Tuple[bool, Optional[str]]:
    """Verify both HTTP status and 2xx platform-specific business error codes."""
    if not (200 <= status_code < 300):
        return False, f"HTTP {status_code}"

    plat = (platform or "generic").strip().lower()
    if plat == "generic" or not body_text or not body_text.strip():
        return True, None

    try:
        body = json.loads(body_text)
    except json.JSONDecodeError:
        return True, None

    if not isinstance(body, dict):
        return True, None

    if plat in ("feishu", "lark"):
        code = body.get("code", body.get("StatusCode"))
        if code is not None and code != 0:
            msg = body.get("msg") or body.get("StatusMessage") or f"code={code}"
            return False, f"飞书业务错误: {msg} (code={code})"
    elif plat == "dingtalk":
        errcode = body.get("errcode")
        if errcode is not None and errcode != 0:
            return False, f"钉钉业务错误: {body.get('errmsg', '')} (errcode={errcode})"
    elif plat == "slack":
        if body.get("ok") is False:
            return False, f"Slack 业务错误: {body.get('error', 'unknown')}"
    elif plat == "discord":
        if body.get("code") is not None and body.get("message"):
            return False, f"Discord 业务错误: {body['message']} (code={body['code']})"

    return True, None
