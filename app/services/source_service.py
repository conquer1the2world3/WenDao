"""WenDao v2.0 Source fetching & unified Item pool ingestion service."""

from __future__ import annotations

import hashlib
import logging
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.v2 import (
    ContentCategory,
    Item,
    ItemSource,
    ItemStatus,
    ProviderType,
    Source,
)
from app.services.ai_service import AIService
from app.services.audio_transcription import AudioTranscriptionService
from app.services.content_fetcher import (
    ContentFetcher,
    enrich_lingowhale_items_fulltext,
    fetch_lingowhale_daily_all,
    fetch_rss_feed,
    flatten_lingowhale_dailies_to_items,
    normalize_folo_view,
    resolve_rss_feed_url,
)
from app.services.dedup_service import normalize_url

logger = logging.getLogger(__name__)

_content_fetcher = ContentFetcher()
_audio_service = AudioTranscriptionService()
_ai_service = AIService()


def _parse_datetime(value: Any) -> Optional[datetime]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, (int, float)):
        try:
            ts = float(value)
            if ts > 1e12:
                ts /= 1000.0
            return datetime.fromtimestamp(ts, tz=timezone.utc)
        except Exception:
            return None
    raw = str(value).strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        pass
    try:
        from email.utils import parsedate_to_datetime
        dt = parsedate_to_datetime(raw)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def compute_canonical_url(raw_item: Dict[str, Any], source: Source) -> str:
    """Compute a deterministic canonical URL (or synthetic URN) for deduplication."""
    raw_url = str(raw_item.get("url") or raw_item.get("link") or "").strip()
    norm = normalize_url(raw_url)
    if norm:
        return norm[:2048]
    # Fallback deterministic identifier when no HTTP URL exists (e.g., reminder / audio / entry_id)
    key_parts = [
        source.provider,
        str(raw_item.get("entry_id") or raw_item.get("lingowhale_entry_id") or raw_item.get("daily_id") or ""),
        str(raw_item.get("title") or "").strip().lower(),
    ]
    digest = hashlib.sha256("|".join(key_parts).encode("utf-8")).hexdigest()[:32]
    return f"urn:wendao:{source.provider}:{digest}"


def _extract_images(raw_item: Dict[str, Any]) -> Tuple[Optional[str], List[str]]:
    imgs: List[str] = []
    raw_imgs = raw_item.get("images") or []
    if isinstance(raw_imgs, list):
        for img in raw_imgs:
            if isinstance(img, str) and img.strip() and img not in imgs:
                imgs.append(img.strip())
    cover = str(raw_item.get("cover_image") or raw_item.get("image") or "").strip() or None
    if cover and cover not in imgs:
        imgs.insert(0, cover)
    if not cover and imgs:
        cover = imgs[0]
    return cover, imgs


def _extract_external_id(raw_item: Dict[str, Any]) -> Optional[str]:
    for key in ("entry_id", "lingowhale_entry_id", "daily_id", "id", "guid"):
        val = raw_item.get(key)
        if val:
            return str(val)[:512]
    return None


async def _fetch_raw_items_for_source(
    source: Source,
    *,
    session: Optional[AsyncSession] = None,
) -> List[Dict[str, Any]]:
    """Dispatch to the appropriate upstream fetcher based on source.provider."""
    provider = (source.provider or "").lower()
    cfg = dict(source.fetch_config or {})

    if provider == ProviderType.ZHIHU.value:
        res = await _content_fetcher.fetch_zhihu_hotlist()
        if not res.get("success"):
            raise RuntimeError(res.get("error") or "知乎热榜抓取失败")
        return list(res.get("items") or [])

    if provider == ProviderType.LINGOWHALE.value:
        limit = int(cfg.get("lingowhale_limit", 1))
        max_pages = int(cfg.get("lingowhale_max_pages", 50))
        include_detail = bool(cfg.get("include_detail", True))
        detail_max = int(cfg.get("lingowhale_detail_max") or max(limit, 1))
        page_size = int(cfg.get("lingowhale_page_size", 20))
        user_id = cfg.get("user_id") or None
        fetch_res = await fetch_lingowhale_daily_all(
            user_id=user_id,
            page_size=page_size,
            max_pages=max_pages,
            include_detail=include_detail,
            detail_max_pages=detail_max,
        )
        if not fetch_res.get("success"):
            raise RuntimeError(fetch_res.get("error") or "语鲸日报抓取失败")
        dailies = list(fetch_res.get("items") or [])
        if limit > 0:
            dailies = dailies[:limit]
        flat_items = flatten_lingowhale_dailies_to_items(dailies)
        if cfg.get("lingowhale_fetch_full_text", False) and flat_items:
            await enrich_lingowhale_items_fulltext(flat_items)
        return flat_items

    if provider == ProviderType.FOLO.value:
        view = normalize_folo_view(cfg.get("folo_view") or "articles")
        limit = int(cfg.get("folo_limit", 10))
        token = cfg.get("folo_token") or None
        unread_only = bool(cfg.get("unread_only", True))
        res = await _content_fetcher.fetch_folo_timeline(
            token=token,
            limit=limit,
            view=view,
            unread_only=unread_only,
            required_unread=limit if unread_only else None,
        )
        if not res.get("success"):
            raise RuntimeError(res.get("error") or f"Folo({view}) 抓取失败")
        items = list(res.get("items") or [])
        # For podcast/audio items, reuse existing transcription if already in DB; otherwise transcribe
        if source.category == ContentCategory.PODCAST.value or view in ("audios", "4"):
            for it in items:
                audio_url = it.get("audio_url")
                if audio_url and not it.get("transcription"):
                    existing_trans = None
                    if session is not None:
                        canon = compute_canonical_url(it, source)
                        existing_row = (
                            await session.execute(select(Item).where(Item.canonical_url == canon))
                        ).scalar_one_or_none()
                        if existing_row and isinstance(existing_row.audio_meta, dict):
                            existing_trans = existing_row.audio_meta.get("transcription")
                    if existing_trans:
                        it["transcription"] = existing_trans
                        logger.info(f"复用已有音频转写，跳过重复 Whisper ({it.get('title', '')[:40]})")
                        continue
                    try:
                        transcript = await _audio_service.transcribe_from_url(audio_url)
                        it["transcription"] = transcript
                    except Exception as exc:
                        logger.warning(f"音频转写失败 ({it.get('title', '')[:40]}): {exc}")
        return items

    if provider == ProviderType.RSS.value:
        feed_url = resolve_rss_feed_url(cfg)
        if not feed_url:
            raise RuntimeError("RSS 源缺少 feed_url 或 rsshub_route")
        limit = max(1, min(int(cfg.get("rss_limit", settings.RSS_DEFAULT_LIMIT)), 50))
        res = await fetch_rss_feed(feed_url, limit=limit)
        if not res.get("success"):
            raise RuntimeError(res.get("error") or f"RSS 抓取失败: {feed_url}")
        items = list(res.get("items") or [])
        if items and cfg.get("extract_full_text"):
            import asyncio
            from app.services.extractors import extract_article_text

            sem = asyncio.Semaphore(3)

            async def _extract_one(it: Dict[str, Any]) -> None:
                u = str(it.get("url") or it.get("link") or "").strip()
                if not u:
                    return
                async with sem:
                    try:
                        extracted = await extract_article_text(u)
                        if extracted and len(extracted) > len(str(it.get("content") or it.get("summary") or "")):
                            it["content"] = extracted
                    except Exception:
                        pass

            await asyncio.gather(*[_extract_one(it) for it in items])
        return items

    if provider == ProviderType.REMINDER.value:
        msg = str(cfg.get("message") or source.name).strip()
        ts_key = datetime.now(timezone.utc).strftime("%Y-%m-%d-%H-%M")
        return [{
            "title": source.name,
            "summary": msg,
            "content": msg,
            "url": "",
            "entry_id": f"reminder:{source.id}:{ts_key}",
            "published_at": datetime.now(timezone.utc).isoformat(),
        }]

    if provider == ProviderType.WEATHER.value:
        city = cfg.get("city") or "Beijing"
        res = await _content_fetcher.fetch_weather(city)
        if not res.get("success"):
            raise RuntimeError(res.get("error") or "天气抓取失败")
        return list(res.get("items") or [{
            "title": f"{city} 天气预报",
            "summary": str(res.get("summary") or ""),
            "content": str(res.get("summary") or ""),
            "entry_id": f"weather:{city}:{datetime.now(timezone.utc).strftime('%Y-%m-%d')}",
        }])

    if provider == ProviderType.STOCK.value:
        symbol = cfg.get("symbol") or "AAPL"
        res = await _content_fetcher.fetch_stock(symbol)
        if not res.get("success"):
            raise RuntimeError(res.get("error") or "股票抓取失败")
        return list(res.get("items") or [{
            "title": f"{symbol} 行情动态",
            "summary": str(res.get("summary") or ""),
            "content": str(res.get("summary") or ""),
            "entry_id": f"stock:{symbol}:{datetime.now(timezone.utc).strftime('%Y-%m-%d')}",
        }])

    # Custom / fallback
    custom_msg = str(cfg.get("message") or cfg.get("content") or "").strip()
    if custom_msg:
        return [{
            "title": source.name,
            "summary": custom_msg,
            "content": custom_msg,
            "entry_id": f"custom:{source.id}:{datetime.now(timezone.utc).strftime('%Y-%m-%d-%H')}",
        }]
    return []


async def ingest_raw_items(
    session: AsyncSession,
    source: Source,
    raw_items: List[Dict[str, Any]],
) -> Tuple[int, int, List[Item]]:
    """Upsert raw items into the unified Item pool with cross-category URL deduplication.

    Returns (inserted_count, merged_duplicates_count, touched_items).
    """
    inserted = 0
    merged = 0
    touched: List[Item] = []

    for raw in raw_items:
        canonical = compute_canonical_url(raw, source)
        stmt = select(Item).where(Item.canonical_url == canonical)
        existing = (await session.execute(stmt)).scalar_one_or_none()

        raw_url = str(raw.get("url") or raw.get("link") or "").strip()
        fallback_url = str(raw.get("fallback_url") or "").strip() or None
        title = str(raw.get("title") or "").strip()[:500]
        summary = str(raw.get("summary") or "").strip()
        content = str(raw.get("content") or "").strip()
        content_html = raw.get("content_html")
        author = str(raw.get("author") or raw.get("feed_title") or "").strip()[:200] or None
        cover_image, images = _extract_images(raw)
        viewpoints = list(raw.get("viewpoints") or []) if isinstance(raw.get("viewpoints"), list) else []
        published_at = _parse_datetime(raw.get("published_at") or raw.get("published"))
        ext_id = _extract_external_id(raw)

        audio_meta: Optional[Dict[str, Any]] = None
        if raw.get("audio_url") or raw.get("transcription") or raw.get("audio_meta"):
            audio_meta = dict(raw.get("audio_meta") or {})
            if raw.get("audio_url"):
                audio_meta["audio_url"] = raw["audio_url"]
            if raw.get("duration_sec"):
                audio_meta["duration_sec"] = raw["duration_sec"]
            if raw.get("transcription"):
                audio_meta["transcription"] = raw["transcription"]

        extra_meta: Dict[str, Any] = {}
        for k in ("entry_id", "folo_token", "lingowhale_entry_id", "hot", "feed_title", "source_type"):
            if raw.get(k) is not None:
                extra_meta[k] = raw[k]

        if existing is not None:
            merged += 1
            # Merge richer fields into existing item (shared dedup between news & article)
            if len(content) > len(existing.content or ""):
                existing.content = content
            if len(summary) > len(existing.summary or ""):
                existing.summary = summary
            if not existing.content_html and content_html:
                existing.content_html = content_html
            if not existing.fallback_url and fallback_url:
                existing.fallback_url = fallback_url
            if not existing.author and author:
                existing.author = author
            if not existing.cover_image and cover_image:
                existing.cover_image = cover_image
            if images:
                merged_imgs = list(existing.images or [])
                for im in images:
                    if im not in merged_imgs:
                        merged_imgs.append(im)
                existing.images = merged_imgs
            if viewpoints and not existing.viewpoints:
                existing.viewpoints = viewpoints
            if audio_meta:
                cur_am = dict(existing.audio_meta or {})
                cur_am.update({k: v for k, v in audio_meta.items() if v is not None})
                existing.audio_meta = cur_am
            if extra_meta:
                cur_em = dict(existing.extra_meta or {})
                cur_em.update(extra_meta)
                existing.extra_meta = cur_em
            if not existing.published_at and published_at:
                existing.published_at = published_at

            # Link source if not already linked
            link_exists = await session.execute(
                select(ItemSource).where(
                    ItemSource.item_id == existing.id,
                    ItemSource.source_id == source.id,
                )
            )
            if link_exists.scalar_one_or_none() is None:
                session.add(
                    ItemSource(
                        item_id=existing.id,
                        source_id=source.id,
                        source_name=source.name,
                        provider=source.provider,
                        external_id=ext_id,
                    )
                )
            touched.append(existing)
        else:
            inserted += 1
            item = Item(
                category=source.category,
                canonical_url=canonical,
                url=raw_url,
                fallback_url=fallback_url,
                title=title or "(无标题)",
                summary=summary or content[:400],
                content=content,
                content_html=content_html,
                author=author,
                cover_image=cover_image,
                images=images,
                viewpoints=viewpoints,
                audio_meta=audio_meta,
                status=ItemStatus.NEW.value,
                published_at=published_at,
                fetched_at=datetime.now(timezone.utc),
                extra_meta=extra_meta,
            )
            session.add(item)
            await session.flush()
            session.add(
                ItemSource(
                    item_id=item.id,
                    source_id=source.id,
                    source_name=source.name,
                    provider=source.provider,
                    external_id=ext_id,
                )
            )
            touched.append(item)

    return inserted, merged, touched


async def enrich_podcast_item(item: Item) -> bool:
    """Populate full_translation, structured vocabulary, and Chinese summary for a transcribed podcast Item."""
    am = dict(item.audio_meta or {})
    transcript = str(am.get("transcription") or "").strip()
    if not transcript:
        return False

    updated = False
    if not (am.get("full_translation") or "").strip():
        trans_res = await _ai_service.generate_full_transcription_translation(transcript)
        if trans_res.get("success") and trans_res.get("content"):
            am["full_translation"] = trans_res["content"]
            updated = True
        else:
            logger.warning(f"播客全文翻译失败 ({item.title[:40]}): {trans_res.get('error')}")

    if not am.get("vocabulary"):
        notes_res = await _ai_service.generate_podcast_study_notes(transcript, title=item.title)
        if notes_res.get("success"):
            if notes_res.get("vocabulary"):
                am["vocabulary"] = notes_res["vocabulary"]
                updated = True
            if notes_res.get("summary"):
                item.summary = notes_res["summary"]
                updated = True
        else:
            logger.warning(f"播客词汇表生成失败 ({item.title[:40]}): {notes_res.get('error')}")

    if updated:
        item.audio_meta = am
    return updated


async def fetch_and_ingest_source(
    session: AsyncSession,
    source: Source,
) -> Dict[str, Any]:
    """Fetch upstream content for a Source, ingest into Item pool, and update Source stats."""
    t0 = time.monotonic()
    now = datetime.now(timezone.utc)
    source_id = source.id
    source_name = source.name
    source_category = source.category
    try:
        raw_items = await _fetch_raw_items_for_source(source, session=session)
        inserted, merged, touched = await ingest_raw_items(session, source, raw_items)
        if source_category == ContentCategory.PODCAST.value:
            for it in touched:
                await enrich_podcast_item(it)
        source.last_fetched_at = now
        source.last_status = "ok"
        source.last_error = None
        source.last_fetched_count = len(raw_items)
        await session.commit()
        duration_ms = int((time.monotonic() - t0) * 1000)
        logger.info(
            f"Source 抓取完成 [{source_name}]: fetched={len(raw_items)}, "
            f"inserted={inserted}, merged={merged}, {duration_ms}ms"
        )
        return {
            "source_id": str(source_id),
            "fetched": len(raw_items),
            "inserted": inserted,
            "merged_duplicates": merged,
            "duration_ms": duration_ms,
        }
    except Exception as exc:
        await session.rollback()
        # Persist error status on source using captured source_id (avoid touching expired ORM attrs)
        try:
            src_row = await session.get(Source, source_id)
            if src_row is not None:
                src_row.last_fetched_at = now
                src_row.last_status = "error"
                src_row.last_error = str(exc)[:1000]
                await session.commit()
        except Exception:
            await session.rollback()
        logger.error(f"Source 抓取失败 [{source_name}]: {exc}")
        raise


def source_to_dict(source: Source) -> Dict[str, Any]:
    return {
        "id": str(source.id),
        "name": source.name,
        "provider": source.provider,
        "category": source.category,
        "fetch_config": dict(source.fetch_config or {}),
        "fetch_cron": source.fetch_cron,
        "enabled": source.enabled,
        "last_fetched_at": source.last_fetched_at,
        "last_status": source.last_status,
        "last_error": source.last_error,
        "last_fetched_count": source.last_fetched_count,
        "created_at": source.created_at,
    }


def item_to_dict(
    item: Item,
    *,
    include_detail: bool = False,
    public_base_url: Optional[str] = None,
) -> Dict[str, Any]:
    sources_list = [
        {
            "source_id": str(link.source_id) if link.source_id else None,
            "name": link.source_name,
            "provider": link.provider,
        }
        for link in (item.source_links or [])
    ]
    # List view omits heavy transcription/full_translation from audio_meta
    audio_meta: Optional[Dict[str, Any]] = None
    if isinstance(item.audio_meta, dict):
        audio_meta = dict(item.audio_meta)
        orig_audio = str(audio_meta.get("audio_url") or "").strip()
        if orig_audio:
            proxy_path = f"/api/v1/items/{item.id}/audio"
            proxy_url = f"{public_base_url.rstrip('/')}{proxy_path}" if public_base_url else proxy_path
            audio_meta["source_audio_url"] = orig_audio
            audio_meta["proxy_url"] = proxy_url
            audio_meta["audio_url"] = proxy_url
        if not include_detail:
            audio_meta = {
                k: v
                for k, v in audio_meta.items()
                if k not in ("transcription", "full_translation")
            }

    base: Dict[str, Any] = {
        "id": str(item.id),
        "category": item.category,
        "title": item.title,
        "summary": item.summary,
        "url": item.url,
        "fallback_url": item.fallback_url,
        "author": item.author,
        "cover_image": item.cover_image,
        "sources": sources_list,
        "merged_count": max(1, len(sources_list)),
        "ai_score": item.ai_score,
        "ai_reason": item.ai_reason,
        "ai_tags": list(item.ai_tags or []),
        "status": item.status,
        "is_read": item.is_read,
        "is_starred": item.is_starred,
        "has_full_content": bool((item.content or "").strip() or (item.content_html or "").strip()),
        "audio_meta": audio_meta,
        "published_at": item.published_at,
        "fetched_at": item.fetched_at,
    }
    if include_detail:
        base.update({
            "content": item.content or "",
            "content_html": item.content_html,
            "images": list(item.images or []),
            "viewpoints": list(item.viewpoints or []),
            "enriched_blocks": list(item.enriched_blocks or []),
        })
    return base
