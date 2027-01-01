import { useEffect, useMemo, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import DOMPurify from 'dompurify';
import {
  ArrowLeft,
  ExternalLink,
  Headphones,
  Sparkles,
  Star,
  BookOpen,
  ArrowRight,
} from 'lucide-react';
import { api } from '../lib/api';
import { formatDuration, formatRelativeTime, getCategoryMeta } from '../lib/categories';
import { getTgWebApp, hapticLight, isTelegramMiniApp, openExternalUrl } from '../lib/telegram';
import { useToast } from './Toast';

interface ItemDetailModalProps {
  itemId: string | null;
  onClose: () => void;
  onOpenItem: (id: string) => void;
  onAskAi: (question: string) => void;
}

export function ItemDetailModal({ itemId, onClose, onOpenItem, onAskAi }: ItemDetailModalProps) {
  const queryClient = useQueryClient();
  const { toast } = useToast();
  const [podTab, setPodTab] = useState<'translation' | 'transcription' | 'vocab'>('translation');

  const { data: item, isLoading, error } = useQuery({
    queryKey: ['item-detail', itemId],
    queryFn: () => api.getItemDetail(itemId!),
    enabled: Boolean(itemId),
  });

  // Auto mark read when opened
  const patchMutation = useMutation({
    mutationFn: ({ id, body }: { id: string; body: { is_read?: boolean; is_starred?: boolean } }) =>
      api.patchItem(id, body),
    onSuccess: (updated) => {
      queryClient.setQueryData(['item-detail', updated.id], (old: Record<string, unknown> | undefined) =>
        old ? { ...old, is_read: updated.is_read, is_starred: updated.is_starred } : old
      );
      queryClient.invalidateQueries({ queryKey: ['items'] });
      queryClient.invalidateQueries({ queryKey: ['items-stats'] });
    },
  });

  useEffect(() => {
    if (item && !item.is_read) {
      patchMutation.mutate({ id: item.id, body: { is_read: true } });
    }
    // Reset podcast tab on item change
    setPodTab('translation');
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [item?.id]);

  // Sync Escape key & Telegram BackButton
  useEffect(() => {
    if (!itemId) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    document.addEventListener('keydown', onKey);
    const prevOverflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';

    const wa = getTgWebApp();
    if (wa && isTelegramMiniApp() && wa.BackButton) {
      wa.BackButton.show();
      wa.BackButton.onClick(onClose);
    }

    return () => {
      document.removeEventListener('keydown', onKey);
      document.body.style.overflow = prevOverflow;
      if (wa && isTelegramMiniApp() && wa.BackButton) {
        wa.BackButton.offClick(onClose);
        wa.BackButton.hide();
      }
    };
  }, [itemId, onClose]);

  const sanitizedHtml = useMemo(() => {
    if (!item?.content_html) return '';
    return DOMPurify.sanitize(item.content_html, {
      USE_PROFILES: { html: true },
      ADD_ATTR: ['target', 'rel'],
    });
  }, [item?.content_html]);

  if (!itemId) return null;

  const cs = item ? getCategoryMeta(item.category) : getCategoryMeta('news');
  const openUrl = item?.url || item?.fallback_url || '';

  function handleToggleStar() {
    if (!item) return;
    hapticLight();
    const next = !item.is_starred;
    patchMutation.mutate(
      { id: item.id, body: { is_starred: next } },
      {
        onSuccess: () => toast(next ? '已收藏' : '已取消收藏'),
        onError: (e) => toast(e instanceof Error ? e.message : '操作失败', 'error'),
      }
    );
  }

  return (
    <div
      className="fixed inset-0 z-50 flex flex-col lg:items-center lg:bg-black/45 lg:backdrop-blur-[2px]"
      style={{ background: undefined }}
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div
        className="w-full h-full lg:max-w-2xl lg:my-6 lg:h-[calc(100dvh-3rem)] lg:rounded-3xl lg:border flex flex-col overflow-hidden shadow-2xl"
        style={{ background: 'var(--bg)', borderColor: 'var(--border)', color: 'var(--text)' }}
      >
        {/* 顶栏 */}
        <header
          className="px-3 py-2.5 pt-safe flex items-center justify-between border-b shrink-0"
          style={{ background: 'var(--surface)', borderColor: 'var(--border-soft)' }}
        >
          <button
            type="button"
            onClick={onClose}
            className="min-h-[40px] px-2.5 rounded-xl flex items-center gap-1 text-xs font-semibold cursor-pointer"
            style={{ color: 'var(--accent)' }}
          >
            <ArrowLeft className="w-4 h-4" />
            返回
          </button>
          <span className="text-xs font-medium" style={{ color: 'var(--text-3)' }}>
            {cs.emoji} {cs.label}
          </span>
          <button
            type="button"
            onClick={handleToggleStar}
            disabled={!item}
            aria-label="收藏"
            className="w-10 h-10 rounded-xl flex items-center justify-center cursor-pointer"
            style={{ color: item?.is_starred ? 'var(--accent)' : 'var(--text-3)' }}
          >
            <Star className="w-5 h-5" fill={item?.is_starred ? 'currentColor' : 'none'} />
          </button>
        </header>

        {/* 正文滚动区 */}
        <div className="flex-1 overflow-y-auto px-4 sm:px-6 py-5 space-y-4">
          {isLoading && (
            <div className="space-y-3">
              <div className="h-4 w-32 rounded-lg skeleton" />
              <div className="h-7 w-full rounded-lg skeleton" />
              <div className="h-7 w-3/4 rounded-lg skeleton" />
              <div className="h-24 w-full rounded-2xl skeleton" />
              <div className="h-48 w-full rounded-2xl skeleton" />
            </div>
          )}

          {error && (
            <div
              className="rounded-2xl p-4 border text-xs"
              style={{ background: 'var(--err-bg)', borderColor: 'var(--border)', color: 'var(--err-text)' }}
            >
              加载详情失败：{error instanceof Error ? error.message : '未知错误'}
            </div>
          )}

          {item && (
            <>
              {/* 元信息 */}
              <div className="flex flex-wrap items-center gap-1.5 text-xs" style={{ color: 'var(--text-3)' }}>
                {item.sources.length > 0 && (
                  <span className="font-medium" style={{ color: 'var(--text-2)' }}>
                    {item.sources.map((s) => s.name).join(' · ')}
                  </span>
                )}
                {item.author && <span>· {item.author}</span>}
                <span>· {formatRelativeTime(item.published_at || item.fetched_at)}</span>
                {item.ai_score !== null && item.ai_score !== undefined && (
                  <span
                    className="px-2 py-0.5 rounded-md font-mono font-semibold"
                    style={{ background: 'var(--score-bg)', color: 'var(--score-text)' }}
                  >
                    AI {item.ai_score.toFixed(1)}
                  </span>
                )}
              </div>

              {/* 标题 */}
              <h1 className="font-editorial text-xl sm:text-2xl font-bold leading-snug">{item.title}</h1>

              {/* 入选理由条（Pass-1 评分模型生成，仅在存在时展示） */}
              {item.ai_reason && (
                <div
                  className="rounded-2xl px-3.5 py-2.5 border text-xs leading-relaxed"
                  style={{
                    background: 'var(--accent-soft)',
                    borderColor: 'var(--border)',
                    color: 'var(--accent-text)',
                  }}
                >
                  <strong>入选理由：</strong>
                  {item.ai_reason}
                </div>
              )}

              {/* 播客专属精听模块 */}
              {item.category === 'podcast' && item.audio_meta && (
                <div
                  className="rounded-2xl p-4 border space-y-3"
                  style={{ background: 'var(--surface)', borderColor: 'var(--border)' }}
                >
                  <div className="flex items-center justify-between text-xs">
                    <span className="font-semibold flex items-center gap-1.5">
                      <Headphones className="w-4 h-4" style={{ color: 'var(--cat-podcast-bar)' }} />
                      播客精听
                    </span>
                    {item.audio_meta.duration_sec ? (
                      <span className="font-mono" style={{ color: 'var(--text-3)' }}>
                        {formatDuration(item.audio_meta.duration_sec)}
                      </span>
                    ) : null}
                  </div>

                  {item.audio_meta.audio_url && (
                    <audio controls className="w-full h-10" src={item.audio_meta.audio_url} preload="none">
                      你的浏览器不支持音频播放
                    </audio>
                  )}

                  {(item.audio_meta.full_translation ||
                    item.audio_meta.transcription ||
                    (item.audio_meta.vocabulary && item.audio_meta.vocabulary.length > 0)) && (
                    <>
                      <div
                        className="grid grid-cols-3 gap-1 p-1 rounded-xl text-xs"
                        style={{ background: 'var(--surface-2)' }}
                      >
                        <button
                          type="button"
                          onClick={() => setPodTab('translation')}
                          className="py-1.5 rounded-lg font-medium cursor-pointer transition"
                          style={{
                            background: podTab === 'translation' ? 'var(--surface)' : 'transparent',
                            color: podTab === 'translation' ? 'var(--accent)' : 'var(--text-2)',
                          }}
                        >
                          中文译文
                        </button>
                        <button
                          type="button"
                          onClick={() => setPodTab('transcription')}
                          className="py-1.5 rounded-lg font-medium cursor-pointer transition"
                          style={{
                            background: podTab === 'transcription' ? 'var(--surface)' : 'transparent',
                            color: podTab === 'transcription' ? 'var(--accent)' : 'var(--text-2)',
                          }}
                        >
                          英文原文
                        </button>
                        <button
                          type="button"
                          onClick={() => setPodTab('vocab')}
                          className="py-1.5 rounded-lg font-medium cursor-pointer transition"
                          style={{
                            background: podTab === 'vocab' ? 'var(--surface)' : 'transparent',
                            color: podTab === 'vocab' ? 'var(--accent)' : 'var(--text-2)',
                          }}
                        >
                          词汇表 ({item.audio_meta.vocabulary?.length || 0})
                        </button>
                      </div>

                      <div className="text-sm leading-relaxed whitespace-pre-wrap" style={{ color: 'var(--text-2)' }}>
                        {podTab === 'translation' &&
                          (item.audio_meta.full_translation || '暂无中文全文翻译')}
                        {podTab === 'transcription' &&
                          (item.audio_meta.transcription || '暂无原声转写文本')}
                        {podTab === 'vocab' && (
                          <div className="space-y-2">
                            {item.audio_meta.vocabulary && item.audio_meta.vocabulary.length > 0 ? (
                              item.audio_meta.vocabulary.map((v, idx) => (
                                <div
                                  key={`${v.term}-${idx}`}
                                  className="p-2.5 rounded-xl border"
                                  style={{ background: 'var(--bg)', borderColor: 'var(--border-soft)' }}
                                >
                                  <div className="text-xs font-mono font-bold" style={{ color: 'var(--accent)' }}>
                                    {v.term}
                                  </div>
                                  <div className="text-xs mt-0.5" style={{ color: 'var(--text-2)' }}>
                                    {v.meaning}
                                  </div>
                                </div>
                              ))
                            ) : (
                              <span className="text-xs" style={{ color: 'var(--text-3)' }}>
                                本期暂无重点词汇表
                              </span>
                            )}
                          </div>
                        )}
                      </div>
                    </>
                  )}
                </div>
              )}

              {/* 核心观点 viewpoints */}
              {item.viewpoints && item.viewpoints.length > 0 && (
                <div
                  className="rounded-2xl p-4 border space-y-2"
                  style={{ background: 'var(--surface)', borderColor: 'var(--border)' }}
                >
                  <div className="text-xs font-semibold flex items-center gap-1.5" style={{ color: 'var(--text)' }}>
                    <BookOpen className="w-3.5 h-3.5" style={{ color: 'var(--accent)' }} />
                    核心观点
                  </div>
                  <ul className="space-y-1.5 text-xs leading-relaxed list-disc pl-4" style={{ color: 'var(--text-2)' }}>
                    {item.viewpoints.map((vp, idx) => (
                      <li key={idx}>{vp}</li>
                    ))}
                  </ul>
                </div>
              )}

              {/* AI 块级富化 enriched_blocks（含前情提要与旧文跳转） */}
              {item.enriched_blocks &&
                item.enriched_blocks.length > 0 &&
                item.enriched_blocks.map((block, idx) => (
                  <div
                    key={block.id || idx}
                    className="rounded-2xl p-4 border space-y-2.5"
                    style={{ background: 'var(--surface)', borderColor: 'var(--border)' }}
                  >
                    <div className="text-xs font-semibold flex items-center gap-1.5" style={{ color: 'var(--accent)' }}>
                      <Sparkles className="w-3.5 h-3.5" />
                      {block.title}
                    </div>
                    <div className="text-sm leading-relaxed whitespace-pre-wrap" style={{ color: 'var(--text-2)' }}>
                      {block.content}
                    </div>
                    {block.refs && block.refs.length > 0 && (
                      <div className="space-y-1.5 pt-1">
                        {block.refs.map((ref, rIdx) => (
                          <button
                            key={rIdx}
                            type="button"
                            disabled={!ref.item_id}
                            onClick={() => ref.item_id && onOpenItem(ref.item_id)}
                            className="w-full text-left px-3 py-2 rounded-xl border text-xs flex items-center justify-between gap-2 cursor-pointer disabled:opacity-60"
                            style={{ background: 'var(--surface-2)', borderColor: 'var(--border-soft)' }}
                          >
                            <span className="truncate">
                              关联历史 · {ref.title || ref.source || '查看旧文'}{' '}
                              {ref.date ? `(${ref.date})` : ''}
                            </span>
                            {ref.item_id && <ArrowRight className="w-3.5 h-3.5 shrink-0" style={{ color: 'var(--accent)' }} />}
                          </button>
                        ))}
                      </div>
                    )}
                  </div>
                ))}

              {/* 原文正文区：优先 content_html -> content -> summary（知乎/社媒/播客原文存于 summary） */}
              {(() => {
                const bodyText = (item.content || '').trim() || (item.summary || '').trim();
                const hasBody = Boolean(sanitizedHtml || bodyText);
                const hasAiSection = Boolean(
                  (item.enriched_blocks && item.enriched_blocks.length > 0) ||
                    (item.viewpoints && item.viewpoints.length > 0) ||
                    (item.category === 'podcast' && item.audio_meta)
                );
                const htmlHasImg = Boolean(sanitizedHtml && /<img\b/i.test(sanitizedHtml));
                const showImages = Boolean(item.images && item.images.length > 0 && !htmlHasImg);

                if (!hasBody && !showImages) return null;

                return (
                  <section
                    className={hasAiSection ? 'pt-3.5 border-t space-y-3' : 'space-y-3'}
                    style={hasAiSection ? { borderColor: 'var(--border-soft)' } : undefined}
                  >
                    {hasAiSection && (
                      <div
                        className="text-xs font-semibold tracking-wider uppercase"
                        style={{ color: 'var(--text-3)' }}
                      >
                        正文
                      </div>
                    )}

                    {sanitizedHtml ? (
                      <div className="article-prose" dangerouslySetInnerHTML={{ __html: sanitizedHtml }} />
                    ) : bodyText ? (
                      <div className="article-prose whitespace-pre-wrap">{bodyText}</div>
                    ) : null}

                    {showImages && (
                      <div className="space-y-2.5 pt-1">
                        {item.images.map((src, idx) => (
                          <img
                            key={idx}
                            src={src}
                            alt=""
                            loading="lazy"
                            className="w-full rounded-2xl border object-cover"
                            style={{ borderColor: 'var(--border-soft)' }}
                          />
                        ))}
                      </div>
                    )}
                  </section>
                );
              })()}

              {/* 标签 */}
              {item.ai_tags && item.ai_tags.length > 0 && (
                <div
                  className="pt-3 border-t flex flex-wrap gap-1.5"
                  style={{ borderColor: 'var(--border-soft)' }}
                >
                  {item.ai_tags.map((tag) => (
                    <span
                      key={tag}
                      className="text-xs px-2.5 py-1 rounded-lg font-medium"
                      style={{ background: 'var(--surface-2)', color: 'var(--text-2)' }}
                    >
                      #{tag}
                    </span>
                  ))}
                </div>
              )}
            </>
          )}
        </div>

        {/* 底部常驻单手操作条 */}
        {item && (
          <footer
            className="px-3.5 pt-2.5 pb-safe border-t flex items-center gap-2 shrink-0"
            style={{ background: 'var(--surface)', borderColor: 'var(--border-soft)' }}
          >
            <button
              type="button"
              onClick={handleToggleStar}
              className="min-h-[42px] px-3.5 rounded-xl text-xs font-medium border flex items-center gap-1 cursor-pointer"
              style={{
                borderColor: item.is_starred ? 'var(--accent)' : 'var(--border)',
                color: item.is_starred ? 'var(--accent)' : 'var(--text)',
                background: item.is_starred ? 'var(--accent-soft)' : 'transparent',
              }}
            >
              <Star className="w-3.5 h-3.5" fill={item.is_starred ? 'currentColor' : 'none'} />
              {item.is_starred ? '已收藏' : '收藏'}
            </button>

            {openUrl && (
              <button
                type="button"
                onClick={() => openExternalUrl(openUrl)}
                className="min-h-[42px] px-3.5 rounded-xl text-xs font-medium border flex items-center gap-1 cursor-pointer"
                style={{ borderColor: 'var(--border)', color: 'var(--text)' }}
              >
                原文
                <ExternalLink className="w-3.5 h-3.5" />
              </button>
            )}

            <button
              type="button"
              onClick={() => {
                onClose();
                onAskAi(`结合我的历史推送，帮我深入解读「${item.title}」并给出延伸背景`);
              }}
              className="flex-1 min-h-[42px] px-3.5 rounded-xl text-xs font-semibold flex items-center justify-center gap-1.5 cursor-pointer"
              style={{ background: 'var(--accent)', color: '#ffffff' }}
            >
              <Sparkles className="w-3.5 h-3.5" />
              针对此条问 AI
            </button>
          </footer>
        )}
      </div>
    </div>
  );
}
