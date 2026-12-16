"""SMTP email delivery and IMAP SUBSCRIBE/UNSUBSCRIBE self-service loop.

Adapted from Horizon's src/services/email.py, backed by Redis set `email:subscribers`.
"""

from __future__ import annotations

import asyncio
import email
import html
import imaplib
import logging
import smtplib
from email.message import EmailMessage
from email.utils import parseaddr
from typing import Any, Dict, List, Optional, Tuple

from app.core.config import settings
from app.core.redis_client import redis_client

logger = logging.getLogger(__name__)

EMAIL_SUBSCRIBERS_KEY = "email:subscribers"


def build_email_html(
    source: str,
    ai_summary: str,
    items: List[Dict[str, Any]],
    telegraph_url: str = "",
) -> Tuple[str, str]:
    """Render both plain-text and safe HTML digest email bodies."""
    plain_lines = [source, "=" * 40]
    if ai_summary:
        plain_lines.extend(["", ai_summary.strip()])

    html_parts = [
        "<html><body style='font-family:system-ui,-apple-system,sans-serif;max-width:680px;margin:0 auto;color:#222;line-height:1.6;'>",
        f"<h2 style='border-bottom:2px solid #2563eb;padding-bottom:8px;'>📬 {html.escape(source)}</h2>",
    ]
    if ai_summary:
        safe_summary = html.escape(ai_summary.strip()).replace("\n", "<br>")
        html_parts.append(
            f"<div style='background:#f8fafc;border-left:4px solid #2563eb;padding:12px 16px;margin:12px 0;'>{safe_summary}</div>"
        )

    if items:
        plain_lines.append("")
        for idx, it in enumerate(items[:20], 1):
            title = str(it.get("title") or "").strip()
            url = str(it.get("url") or it.get("link") or "").strip()
            score = it.get("ai_score")
            reason = str(it.get("ai_reason") or "").strip()
            plain_lines.append(f"{idx}. {title}" + (f" [{score}/10]" if score is not None else ""))
            if url:
                plain_lines.append(f"   {url}")

            title_html = html.escape(title)
            if url:
                title_html = f"<a href='{html.escape(url, quote=True)}' style='color:#1d4ed8;text-decoration:none;'>{title_html}</a>"
            badge = (
                f" <span style='background:#dbeafe;color:#1e40af;padding:2px 6px;border-radius:4px;font-size:12px;'>{score}/10</span>"
                if score is not None
                else ""
            )
            html_parts.append(f"<h3 style='margin:16px 0 6px;'>{idx}. {title_html}{badge}</h3>")
            if reason and reason != "Analysis failed":
                html_parts.append(f"<p style='color:#64748b;font-size:13px;margin:0 0 6px;'>💡 {html.escape(reason)}</p>")

            blocks = it.get("enriched_blocks") or []
            if blocks:
                for blk in blocks:
                    bt = html.escape(str(blk.get("title") or blk.get("id") or ""))
                    bc = html.escape(str(blk.get("content") or "").strip())
                    if bc:
                        html_parts.append(f"<p style='margin:4px 0;'><b>{bt}：</b>{bc}</p>")
                        plain_lines.append(f"   [{blk.get('title', '')}] {blk.get('content', '')}")
            else:
                summary = str(it.get("ai_item_summary") or it.get("summary") or "").strip()
                if summary:
                    html_parts.append(f"<p style='margin:4px 0;color:#334155;'>{html.escape(summary[:500])}</p>")

    if telegraph_url:
        plain_lines.extend(["", f"详情页: {telegraph_url}"])
        html_parts.append(
            f"<p style='margin-top:20px;'><a href='{html.escape(telegraph_url, quote=True)}'>🔗 查看 Telegraph 图文详情</a></p>"
        )

    html_parts.append("</body></html>")
    return "\n".join(plain_lines), "\n".join(html_parts)


def _open_smtp(host: str, port: int) -> smtplib.SMTP:
    """Implicit TLS on port 465, STARTTLS on other ports (Horizon pattern)."""
    if int(port) == 465:
        return smtplib.SMTP_SSL(host, int(port), timeout=20)
    client = smtplib.SMTP(host, int(port), timeout=20)
    client.ehlo()
    client.starttls()
    client.ehlo()
    return client


def _send_smtp_sync(
    recipients: List[str],
    subject: str,
    plain_body: str,
    html_body: str,
) -> Dict[str, Any]:
    host = settings.EMAIL_SMTP_HOST
    port = settings.EMAIL_SMTP_PORT
    user = settings.EMAIL_USERNAME
    password = settings.EMAIL_PASSWORD
    sender = settings.EMAIL_FROM or user

    if not host or not sender or not recipients:
        return {"success": False, "error": "邮件 SMTP 或收件人未配置"}

    sent = 0
    errors: List[str] = []
    with _open_smtp(host, port) as smtp:
        if user and password:
            smtp.login(user, password)
        for rcpt in recipients:
            msg = EmailMessage()
            msg["Subject"] = subject
            msg["From"] = sender
            msg["To"] = rcpt
            msg.set_content(plain_body)
            msg.add_alternative(html_body, subtype="html")
            try:
                smtp.send_message(msg)
                sent += 1
            except Exception as exc:
                errors.append(f"{rcpt}: {exc}")

    if sent > 0:
        return {"success": True, "sent": sent, "errors": errors}
    return {"success": False, "error": "; ".join(errors) or "邮件发送失败"}


class EmailService:
    """Async SMTP digest sender + IMAP SUBSCRIBE/UNSUBSCRIBE manager."""

    async def get_recipients(self, explicit_recipients: Optional[List[str]] = None) -> List[str]:
        merged: List[str] = []
        for addr in (explicit_recipients or []):
            if addr and addr not in merged:
                merged.append(addr)
        for addr in (settings.EMAIL_TO or []):
            if addr and addr not in merged:
                merged.append(addr)
        if redis_client.redis:
            try:
                subs = await redis_client.redis.smembers(EMAIL_SUBSCRIBERS_KEY)
                for addr in sorted(subs or []):
                    if addr and addr not in merged:
                        merged.append(addr)
            except Exception as exc:
                logger.warning(f"读取邮件订阅者列表失败: {exc}")
        return merged

    async def send_digest(
        self,
        source: str,
        ai_summary: str,
        items: List[Dict[str, Any]],
        *,
        telegraph_url: str = "",
        recipients: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        targets = await self.get_recipients(recipients)
        if not targets:
            return {"success": False, "error": "未配置收件人 (EMAIL_TO 或 email:subscribers)"}
        plain_body, html_body = build_email_html(source, ai_summary, items, telegraph_url)
        subject = f"[AI订阅助手] {source}"
        try:
            return await asyncio.to_thread(
                _send_smtp_sync, targets, subject, plain_body, html_body
            )
        except Exception as exc:
            logger.error(f"SMTP 邮件发送异常: {exc}")
            return {"success": False, "error": f"SMTP 邮件发送失败: {exc}"}

    @staticmethod
    def _poll_imap_sync() -> Tuple[List[str], List[str]]:
        """Poll IMAP UNSEEN messages for SUBSCRIBE / UNSUBSCRIBE subjects before marking seen."""
        host = settings.EMAIL_IMAP_HOST
        port = settings.EMAIL_IMAP_PORT
        user = settings.EMAIL_USERNAME
        password = settings.EMAIL_PASSWORD
        if not host or not user or not password:
            return [], []

        subscribes: List[str] = []
        unsubscribes: List[str] = []
        with imaplib.IMAP4_SSL(host, int(port)) as imap:
            imap.login(user, password)
            imap.select("INBOX")
            # Search both keywords before RFC822 fetch marks messages SEEN
            _, sub_nums = imap.search(None, '(UNSEEN SUBJECT "SUBSCRIBE")')
            _, unsub_nums = imap.search(None, '(UNSEEN SUBJECT "UNSUBSCRIBE")')

            sub_ids = set((sub_nums[0] or b"").split())
            unsub_ids = set((unsub_nums[0] or b"").split())
            # UNSUBSCRIBE contains substring SUBSCRIBE; keep them mutually exclusive
            sub_ids -= unsub_ids

            def _extract_sender(num: bytes) -> Optional[str]:
                _, msg_data = imap.fetch(num, "(RFC822)")
                if not msg_data or not isinstance(msg_data[0], tuple):
                    return None
                parsed = email.message_from_bytes(msg_data[0][1])
                _, addr = parseaddr(parsed.get("From", ""))
                addr = (addr or "").strip().lower()
                if not addr or "@" not in addr:
                    return None
                if "noreply" in addr or "no-reply" in addr:
                    return None
                return addr

            for num in sub_ids:
                addr = _extract_sender(num)
                if addr:
                    subscribes.append(addr)
            for num in unsub_ids:
                addr = _extract_sender(num)
                if addr:
                    unsubscribes.append(addr)

        return subscribes, unsubscribes

    async def sync_imap_subscriptions(self) -> Dict[str, int]:
        """Process IMAP SUBSCRIBE/UNSUBSCRIBE requests and update Redis set."""
        if not settings.EMAIL_IMAP_ENABLED or not settings.EMAIL_IMAP_HOST:
            return {"subscribed": 0, "unsubscribed": 0}
        try:
            subs, unsubs = await asyncio.to_thread(self._poll_imap_sync)
            if redis_client.redis:
                for addr in subs:
                    await redis_client.redis.sadd(EMAIL_SUBSCRIBERS_KEY, addr)
                for addr in unsubs:
                    await redis_client.redis.srem(EMAIL_SUBSCRIBERS_KEY, addr)
            if subs or unsubs:
                logger.info(f"IMAP 邮件订阅同步完成: +{len(subs)}, -{len(unsubs)}")
            return {"subscribed": len(subs), "unsubscribed": len(unsubs)}
        except Exception as exc:
            logger.warning(f"IMAP 邮件订阅同步失败: {exc}")
            return {"subscribed": 0, "unsubscribed": 0}


email_service = EmailService()
