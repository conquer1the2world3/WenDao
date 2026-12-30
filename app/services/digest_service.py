"""WenDao v2.0 Category DigestRule execution service."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.database import get_session_factory
from app.core.run_store import run_store
from app.models.v2 import ContentCategory, DigestRule, DigestRun, Item, ItemStatus, Source
from app.services.ai_service import AIService
from app.services.content_fetcher import mark_folo_read
from app.services.dedup_service import (
    apply_balanced_digest,
    deduplicate_items_by_topic,
    filter_and_rank_items,
)
from app.services.notification_service import NotificationService
from app.services.profile_registry import profile_registry
from app.services.rag_service import rag_service
from app.services.source_service import fetch_and_ingest_source

logger = logging.getLogger(__name__)


def digest_rule_to_dict(rule: DigestRule) -> Dict[str, Any]:
    return {
        "id": str(rule.id),
        "name": rule.name,
        "category": rule.category,
        "cron_expression": rule.cron_expression,
        "notification_method": rule.notification_method,
        "webhook_url": rule.webhook_url,
        "ai_style": rule.ai_style,
        "profile": rule.profile,
        "enable_scoring": rule.enable_scoring,
        "score_threshold": rule.score_threshold,
        "max_items": rule.max_items,
        "default_source_limit": rule.default_source_limit,
        "topic_dedup": rule.topic_dedup,
        "enable_enrichment": rule.enable_enrichment,
        "enrich_top_n": rule.enrich_top_n,
        "scoring_rubric": rule.scoring_rubric,
        "enabled": rule.enabled,
        "last_run_at": rule.last_run_at,
    }


def digest_run_to_dict(run: DigestRun) -> Dict[str, Any]:
    return {
        "id": str(run.id),
        "rule_id": str(run.rule_id) if run.rule_id else None,
        "category": run.category,
        "ai_summary": run.ai_summary or "",
        "telegraph_url": run.telegraph_url,
        "item_ids": list(run.item_ids or []),
        "passed_item_ids": list(run.passed_item_ids or []),
        "source_stats": dict(run.source_stats or {}),
        "created_at": run.created_at,
    }


def _item_to_pipeline_dict(item: Item) -> Dict[str, Any]:
    sources = list(item.source_links or [])
    primary_source_name = sources[0].source_name if sources else ""
    primary_provider = sources[0].provider if sources else ""
    merged_sources = [s.source_name for s in sources] if len(sources) > 1 else []
    extra = dict(item.extra_meta or {})
    d: Dict[str, Any] = {
        "item_id": str(item.id),
        "title": item.title,
        "summary": item.summary,
        "content": item.content,
        "content_html": item.content_html,
        "url": item.url,
        "fallback_url": item.fallback_url,
        "author": item.author or "",
        "image": item.cover_image or "",
        "images": list(item.images or []),
        "viewpoints": list(item.viewpoints or []),
        "origin_sub_name": primary_source_name,
        "origin_source_type": primary_provider,
        "source_type": primary_provider,
        "merged_sources": merged_sources,
        "published_at": item.published_at.isoformat() if item.published_at else "",
        "entry_id": extra.get("entry_id", ""),
        "folo_token": extra.get("folo_token", ""),
        "lingowhale_entry_id": extra.get("lingowhale_entry_id", ""),
        "hot": extra.get("hot", ""),
        "feed_title": extra.get("feed_title", primary_source_name),
    }
    if item.audio_meta:
        d["audio_url"] = item.audio_meta.get("audio_url", "")
        d["transcription"] = item.audio_meta.get("transcription", "")
    return d


class DigestService:
    """Executes category-scoped DigestRules over the PostgreSQL Item pool."""

    def __init__(self):
        self.ai_service = AIService()
        self.notification_service = NotificationService()

    async def execute_rule(
        self,
        session: AsyncSession,
        rule: DigestRule,
        *,
        fetch_first: bool = True,
    ) -> DigestRun:
        source_stats: Dict[str, Any] = {}
        now = datetime.now(timezone.utc)

        # 1. Optionally refresh all enabled sources under this rule's category
        if fetch_first:
            src_rows = (
                await session.execute(
                    select(Source).where(
                        Source.category == rule.category,
                        Source.enabled.is_(True),
                    )
                )
            ).scalars().all()

            async def _fetch_one(src_id):
                factory = get_session_factory()
                async with factory() as sub_sess:
                    s = await sub_sess.get(Source, src_id)
                    if s is None:
                        return None
                    sname = s.name
                    try:
                        res = await fetch_and_ingest_source(sub_sess, s)
                        return sname, res
                    except Exception as exc:
                        return sname, {"error": str(exc)}

            if src_rows:
                results = await asyncio.gather(*[_fetch_one(s.id) for s in src_rows])
                for pair in results:
                    if pair:
                        source_stats[pair[0]] = pair[1]

        # 2. Load candidate NEW items for this category (eager-load source_links)
        cand_rows = (
            await session.execute(
                select(Item)
                .options(selectinload(Item.source_links))
                .where(
                    Item.category == rule.category,
                    Item.status == ItemStatus.NEW.value,
                )
                .order_by(desc(Item.published_at), desc(Item.fetched_at))
                .limit(80)
            )
        ).scalars().all()

        item_by_id: Dict[str, Item] = {str(it.id): it for it in cand_rows}
        pipeline_items = [_item_to_pipeline_dict(it) for it in cand_rows]

        run_id_str = run_store.new_run_id(str(rule.id))
        if pipeline_items:
            await run_store.save_stage(
                run_id_str,
                str(rule.id),
                "raw",
                pipeline_items,
                stage_meta={"category": rule.category, "count": len(pipeline_items)},
            )

        selected_dicts: List[Dict[str, Any]] = []
        passed_dicts: List[Dict[str, Any]] = []
        ai_summary = ""
        telegraph_url: Optional[str] = None

        if not pipeline_items:
            # Empty run record
            run = DigestRun(
                rule_id=rule.id,
                category=rule.category,
                ai_summary="",
                telegraph_url=None,
                item_ids=[],
                passed_item_ids=[],
                source_stats=source_stats,
                created_at=now,
            )
            rule.last_run_at = now
            session.add(run)
            await session.commit()
            await session.refresh(run)
            return run

        # 3. Category-specific processing
        if rule.category == ContentCategory.REMINDER.value:
            selected_dicts = pipeline_items
            ai_summary = "\n\n".join(
                it.get("summary") or it.get("title") or "提醒事项"
                for it in selected_dicts
            )
        elif rule.category == ContentCategory.PODCAST.value:
            selected_dicts = pipeline_items[: (rule.max_items or 2)]
            passed_dicts = pipeline_items[len(selected_dicts) :]
            for it_d in selected_dicts:
                transcript = it_d.get("transcription") or ""
                if transcript:
                    trans_res = await self.ai_service.generate_full_transcription_translation(transcript)
                    if trans_res.get("success"):
                        orm_item = item_by_id.get(it_d["item_id"])
                        if orm_item is not None:
                            am = dict(orm_item.audio_meta or {})
                            am["full_translation"] = trans_res["content"]
                            orm_item.audio_meta = am
            ai_ctx = {
                "type": "folo",
                "data": {
                    "source": rule.name,
                    "items": selected_dicts,
                    "folo_view_category": "audio",
                    "total": len(selected_dicts),
                },
                "subscription_name": rule.name,
                "ai_style": rule.ai_style or "normal",
            }
            if selected_dicts and selected_dicts[0].get("transcription"):
                ai_ctx["transcription"] = selected_dicts[0]["transcription"]
            ai_res = await self.ai_service.generate_notification_content(ai_ctx)
            ai_summary = ai_res.get("content", "") if ai_res.get("success") else ""
        else:
            # Standard text/news/article/media/weather/stock pipeline
            profile = None
            if rule.profile:
                profile = profile_registry.get(rule.profile)
            if profile is None:
                fallback_type = "rss" if rule.category == "news" else "folo"
                profile = profile_registry.resolve_for_subscription(fallback_type, {})

            working = list(pipeline_items)
            if rule.enable_scoring:
                scored_all = await self.ai_service.analyze_items(
                    working,
                    source_name=rule.name,
                    rubric=rule.scoring_rubric or "",
                    profile=profile,
                )
                await run_store.save_stage(run_id_str, str(rule.id), "scored", scored_all)
                # Persist scores back to ORM items
                for sd in scored_all:
                    orm_it = item_by_id.get(sd.get("item_id", ""))
                    if orm_it is not None:
                        if sd.get("ai_score") is not None:
                            orm_it.ai_score = float(sd["ai_score"])
                        if sd.get("ai_reason"):
                            orm_it.ai_reason = str(sd["ai_reason"])
                        if sd.get("ai_tags"):
                            orm_it.ai_tags = list(sd["ai_tags"])
                working, _ = filter_and_rank_items(
                    scored_all,
                    score_threshold=rule.score_threshold,
                    max_items=None,
                )
            else:
                scored_all = working

            if rule.topic_dedup and len(working) >= 3:
                working = await deduplicate_items_by_topic(working, self.ai_service)

            selected_dicts = apply_balanced_digest(
                working,
                max_items=rule.max_items,
                default_source_limit=rule.default_source_limit,
            )
            selected_ids_set = {d["item_id"] for d in selected_dicts}
            passed_dicts = [d for d in scored_all if d["item_id"] not in selected_ids_set]

            await run_store.save_stage(
                run_id_str,
                str(rule.id),
                "filtered",
                selected_dicts,
                stage_meta={"selected": len(selected_dicts), "passed": len(passed_dicts)},
            )

            if rule.enable_enrichment and profile is not None and selected_dicts:
                selected_dicts = await self.ai_service.enrich_items(
                    selected_dicts,
                    profile,
                    top_n=max(1, int(rule.enrich_top_n or 5)),
                    history_tool=rag_service.search_for_enrichment,
                )
                for sd in selected_dicts:
                    orm_it = item_by_id.get(sd.get("item_id", ""))
                    if orm_it is not None and sd.get("enriched_blocks"):
                        orm_it.enriched_blocks = list(sd["enriched_blocks"])
                await run_store.save_stage(run_id_str, str(rule.id), "enriched", selected_dicts)

            if selected_dicts:
                ai_ctx = {
                    "type": "digest_pool" if rule.category in ("news", "article") else rule.category,
                    "data": {
                        "source": rule.name,
                        "items": selected_dicts,
                        "total": len(selected_dicts),
                    },
                    "subscription_name": rule.name,
                    "ai_style": rule.ai_style or "normal",
                }
                try:
                    ai_res = await self.ai_service.generate_notification_content(ai_ctx)
                    if ai_res.get("success"):
                        ai_summary = ai_res.get("content", "")
                except Exception as exc:
                    logger.warning(f"Digest AI summary failed ({rule.name}): {exc}")

        # 4. Update item statuses & generate embeddings for RAG
        selected_ids = [d["item_id"] for d in selected_dicts]
        passed_ids = [d["item_id"] for d in passed_dicts]

        for iid in selected_ids:
            orm_it = item_by_id.get(iid)
            if orm_it is not None:
                orm_it.status = ItemStatus.PUSHED.value
                orm_it.pushed_at = now
        for iid in passed_ids:
            orm_it = item_by_id.get(iid)
            if orm_it is not None:
                orm_it.status = ItemStatus.PASSED.value

        # Generate embeddings for selected items (best-effort)
        for iid in selected_ids:
            orm_it = item_by_id.get(iid)
            if orm_it is not None and orm_it.embedding is None:
                await rag_service.embed_item(orm_it)

        # 5. Send notification if we have selected items
        if selected_dicts:
            payload = {
                "source": rule.name,
                "items": selected_dicts,
                "passed_items": passed_dicts,
                "total": len(selected_dicts),
                "ai_summary": ai_summary,
                "skip_ai": rule.category == ContentCategory.REMINDER.value,
                "folo_view_category": "audio" if rule.category == ContentCategory.PODCAST.value else None,
            }
            notif_data = {
                "subscription_id": str(rule.id),
                "type": rule.notification_method or "telegram",
                "webhook_url": rule.webhook_url,
                "subscription_type": rule.category,
                "ai_style": rule.ai_style or "normal",
                "config": {},
                "run_id": run_id_str,
                "data": payload,
                "timestamp": now.isoformat(),
            }
            try:
                notify_res = await self.notification_service.send_notification(notif_data)
                if isinstance(notify_res, dict):
                    telegraph_url = notify_res.get("telegraph_url") or payload.get("telegraph_url")
            except Exception as exc:
                logger.error(f"Digest 推送失败 ({rule.name}): {exc}")
        elif passed_dicts:
            # Mark passed Folo items as read to prevent infinite re-fetching
            folo_by_token: Dict[str, List[str]] = {}
            for d in passed_dicts:
                eid = d.get("entry_id")
                if eid and d.get("source_type") == "folo":
                    tok = d.get("folo_token") or ""
                    folo_by_token.setdefault(tok, []).append(eid)
            for tok, eids in folo_by_token.items():
                asyncio.ensure_future(mark_folo_read(eids, token=tok or None))

        # 6. Persist DigestRun
        run = DigestRun(
            rule_id=rule.id,
            category=rule.category,
            ai_summary=ai_summary,
            telegraph_url=telegraph_url,
            item_ids=selected_ids,
            passed_item_ids=passed_ids,
            source_stats=source_stats,
            created_at=now,
        )
        rule.last_run_at = now
        session.add(run)
        await session.commit()
        await session.refresh(run)
        return run


digest_service = DigestService()
