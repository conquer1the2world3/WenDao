import { useEffect, useMemo, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  CheckCheck,
  Headphones,
  RefreshCw,
  Search,
  Star,
  SlidersHorizontal,
  X,
} from 'lucide-react';
import { api } from '../lib/api';
import {
  CATEGORY_LIST,
  formatDuration,
  formatRelativeTime,
  getCategoryMeta,
} from '../lib/categories';
import { hapticLight } from '../lib/telegram';
import type { ContentCategory, FeedItem } from '../types/api';
import { useToast } from './Toast';

interface FeedTabProps {
  onOpenItem: (itemId: string) => void;
  onJumpToRuns: () => void;
}

const WEEKDAYS = ['星期日', '星期一', '星期二', '星期三', '星期四', '星期五', '星期六'];
const MONTHS = ['一月', '二月', '三月', '四月', '五月', '六月', '七月', '八月', '九月', '十月', '十一月', '十二月'];

export function FeedTab({ onOpenItem, onJumpToRuns }: FeedTabProps) {
  const queryClient = useQueryClient();
  const { toast } = useToast();

  const [category, setCategory] = useState<ContentCategory | 'all'>('all');
  const [statusFilter, setStatusFilter] = useState<'all' | 'pushed' | 'passed' | 'new'>('all');
  const [unreadOnly, setUnreadOnly] = useState(false);
  const [starredOnly, setStarredOnly] = useState(false);
  const [sort, setSort] = useState<'published_desc' | 'score_desc' | 'fetched_desc'>('published_desc');
  const [showSearch, setShowSearch] = useState(false);
  const [rawSearch, setRawSearch] = useState('');
  const [debouncedSearch, setDebouncedSearch] = useState('');
  const [page, setPage] = useState(1);
  const [accumulated, setAccumulated] = useState<FeedItem[]>([]);

  useEffect(() => {
    const t = setTimeout(() => setDebouncedSearch(rawSearch.trim()), 300);
    return () => clearTimeout(t);
  }, [rawSearch]);

  // Reset pagination whenever filters change
  useEffect(() => {
    setPage(1);
    setAccumulated([]);
  }, [category, statusFilter, unreadOnly, starredOnly, sort, debouncedSearch]);

  const statsQuery = useQuery({
    queryKey: ['items-stats'],
    queryFn: () => api.getItemsStats(),
  });

  const itemsQuery = useQuery({
    queryKey: [
      'items',
      { category, statusFilter, unreadOnly, starredOnly, sort, debouncedSearch, page },
    ],
    queryFn: () =>
      api.listItems({
        category: category === 'all' ? null : category,
        status: statusFilter === 'all' ? null : statusFilter,
        is_read: unreadOnly ? false : null,
        is_starred: starredOnly ? true : null,
        q: debouncedSearch || null,
        sort,
        page,
        page_size: 20,
      }),
  });

  useEffect(() => {
    if (!itemsQuery.data) return;
    if (page === 1) {
      setAccumulated(itemsQuery.data.items);
    } else {
      setAccumulated((prev) => {
        const seen = new Set(prev.map((x) => x.id));
        const next = [...prev];
        for (const it of itemsQuery.data.items) {
          if (!seen.has(it.id)) next.push(it);
        }
        return next;
      });
    }
  }, [itemsQuery.data, page]);

  const starMutation = useMutation({
    mutationFn: ({ id, is_starred }: { id: string; is_starred: boolean }) =>
      api.patchItem(id, { is_starred }),
    onSuccess: (updated) => {
      setAccumulated((prev) =>
        prev.map((it) => (it.id === updated.id ? { ...it, is_starred: updated.is_starred } : it))
      );
      queryClient.invalidateQueries({ queryKey: ['items-stats'] });
      toast(updated.is_starred ? '已收藏' : '已取消收藏');
    },
    onError: (e) => toast(e instanceof Error ? e.message : '操作失败', 'error'),
  });

  const batchReadMutation = useMutation({
    mutationFn: () =>
      api.batchMarkRead({
        category: category === 'all' ? undefined : category,
        before: new Date().toISOString(),
        is_read: true,
      }),
    onSuccess: (res) => {
      queryClient.invalidateQueries({ queryKey: ['items'] });
      queryClient.invalidateQueries({ queryKey: ['items-stats'] });
      toast(`已标记 ${res.updated} 条为已读`, 'success');
    },
    onError: (e) => toast(e instanceof Error ? e.message : '批量标记失败', 'error'),
  });

  const visibleCategories = useMemo(() => {
    const coreKeys = new Set<ContentCategory>(['news', 'article', 'podcast', 'reminder']);
    const stats = statsQuery.data?.by_category || {};
    return CATEGORY_LIST.filter((c) => coreKeys.has(c.key) || (stats[c.key]?.total || 0) > 0);
  }, [statsQuery.data]);

  const now = new Date();
  const totalCount = itemsQuery.data?.total ?? 0;
  const hasMore = accumulated.length < totalCount;
  const stats = statsQuery.data;

  function handleRefresh() {
    hapticLight();
    setPage(1);
    queryClient.invalidateQueries({ queryKey: ['items-stats'] });
    queryClient.invalidateQueries({ queryKey: ['items'] });
    toast('已刷新信息流');
  }

  return (
    <div className="px-3.5 sm:px-5 pt-3 pb-6 space-y-3.5">
      {/* 日期头 + 全局统计 + 操作按钮 */}
      <div
        className="flex items-end justify-between gap-2 pb-3 border-b-2"
        style={{ borderColor: 'var(--text)' }}
      >
        <div className="flex items-baseline gap-2.5">
          <span className="font-editorial text-4xl font-bold leading-none">{now.getDate()}</span>
          <div className="leading-tight">
            <div className="font-editorial text-sm font-semibold">
              {MONTHS[now.getMonth()]} · {WEEKDAYS[now.getDay()]}
            </div>
            <div className="text-xs mt-0.5" style={{ color: 'var(--text-3)' }}>
              今日推送{' '}
              <strong style={{ color: 'var(--text)' }}>{stats?.today_pushed ?? '-'}</strong> · 未读{' '}
              <strong style={{ color: 'var(--accent)' }}>{stats?.unread_total ?? '-'}</strong>
            </div>
          </div>
        </div>

        <div className="flex items-center gap-1.5">
          <button
            type="button"
            onClick={() => setShowSearch((v) => !v)}
            aria-label="搜索与筛选"
            className="w-10 h-10 rounded-xl border flex items-center justify-center cursor-pointer transition"
            style={{
              background: showSearch || debouncedSearch || statusFilter !== 'all' ? 'var(--accent-soft)' : 'var(--surface)',
              borderColor: showSearch || debouncedSearch || statusFilter !== 'all' ? 'var(--accent)' : 'var(--border)',
              color: showSearch || debouncedSearch || statusFilter !== 'all' ? 'var(--accent)' : 'var(--text-2)',
            }}
          >
            <Search className="w-4 h-4" />
          </button>

          <button
            type="button"
            onClick={handleRefresh}
            aria-label="刷新"
            className="w-10 h-10 rounded-xl border flex items-center justify-center cursor-pointer"
            style={{ background: 'var(--surface)', borderColor: 'var(--border)', color: 'var(--text-2)' }}
          >
            <RefreshCw className={`w-4 h-4 ${itemsQuery.isFetching ? 'animate-spin' : ''}`} />
          </button>

          <button
            type="button"
            disabled={batchReadMutation.isPending}
            onClick={() => {
              const label = category === 'all' ? '全部' : getCategoryMeta(category).label;
              if (window.confirm(`确定将「${label}」当前所有未读条目标记为已读吗？`)) {
                batchReadMutation.mutate();
              }
            }}
            className="h-10 px-2.5 rounded-xl border text-xs font-medium flex items-center gap-1 cursor-pointer disabled:opacity-50"
            style={{ background: 'var(--surface)', borderColor: 'var(--border)', color: 'var(--text-2)' }}
          >
            <CheckCheck className="w-3.5 h-3.5" />
            <span className="hidden sm:inline">标已读</span>
          </button>
        </div>
      </div>

      {/* 搜索与高级筛选面板 */}
      {showSearch && (
        <div
          className="rounded-2xl p-3 border space-y-2.5"
          style={{ background: 'var(--surface)', borderColor: 'var(--border)' }}
        >
          <div className="relative">
            <Search
              className="w-4 h-4 absolute left-3 top-1/2 -translate-y-1/2"
              style={{ color: 'var(--text-3)' }}
            />
            <input
              type="text"
              value={rawSearch}
              onChange={(e) => setRawSearch(e.target.value)}
              placeholder="全文检索标题 / 摘要 / 正文 (pg_trgm)…"
              className="w-full pl-9 pr-9 py-2 rounded-xl border outline-none"
              style={{ background: 'var(--bg)', borderColor: 'var(--border)', color: 'var(--text)' }}
            />
            {rawSearch && (
              <button
                type="button"
                onClick={() => setRawSearch('')}
                className="w-7 h-7 rounded-lg absolute right-1.5 top-1/2 -translate-y-1/2 flex items-center justify-center cursor-pointer"
                style={{ color: 'var(--text-3)' }}
              >
                <X className="w-3.5 h-3.5" />
              </button>
            )}
          </div>

          <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
            <div className="flex items-center gap-1 flex-wrap">
              {(
                [
                  ['all', '全部状态'],
                  ['pushed', '精选推送'],
                  ['new', '新入池'],
                  ['passed', '低分未入选'],
                ] as const
              ).map(([val, label]) => {
                const active = statusFilter === val;
                return (
                  <button
                    key={val}
                    type="button"
                    onClick={() => setStatusFilter(val)}
                    className="px-2.5 py-1.5 rounded-lg border cursor-pointer font-medium"
                    style={{
                      background: active ? 'var(--accent-soft)' : 'var(--bg)',
                      borderColor: active ? 'var(--accent)' : 'var(--border)',
                      color: active ? 'var(--accent-text)' : 'var(--text-2)',
                    }}
                  >
                    {label}
                  </button>
                );
              })}
            </div>

            <div className="flex items-center gap-1.5">
              <SlidersHorizontal className="w-3.5 h-3.5" style={{ color: 'var(--text-3)' }} />
              <select
                value={sort}
                onChange={(e) => setSort(e.target.value as typeof sort)}
                className="px-2 py-1 rounded-lg border text-xs"
                style={{ background: 'var(--bg)', borderColor: 'var(--border)', color: 'var(--text)' }}
              >
                <option value="published_desc">按发布时间</option>
                <option value="score_desc">按 AI 评分</option>
                <option value="fetched_desc">按入池时间</option>
              </select>
            </div>
          </div>
        </div>
      )}

      {/* 多分类横向 Pill（带未读红点） */}
      <div className="flex items-center gap-1.5 overflow-x-auto no-scrollbar py-0.5">
        <button
          type="button"
          onClick={() => {
            hapticLight();
            setCategory('all');
          }}
          className="shrink-0 min-h-[36px] px-3.5 rounded-full text-xs font-medium flex items-center gap-1.5 cursor-pointer transition border"
          style={{
            background: category === 'all' ? 'var(--text)' : 'var(--surface)',
            color: category === 'all' ? 'var(--bg)' : 'var(--text-2)',
            borderColor: category === 'all' ? 'var(--text)' : 'var(--border)',
          }}
        >
          <span>全部</span>
          {(stats?.unread_total ?? 0) > 0 && (
            <span
              className="px-1.5 py-0.2 rounded-full text-[11px] font-semibold"
              style={{
                background: category === 'all' ? 'var(--accent)' : 'var(--accent-soft)',
                color: category === 'all' ? '#ffffff' : 'var(--accent-text)',
              }}
            >
              {stats?.unread_total}
            </span>
          )}
        </button>

        {visibleCategories.map((c) => {
          const active = category === c.key;
          const unread = stats?.by_category?.[c.key]?.unread ?? 0;
          return (
            <button
              key={c.key}
              type="button"
              onClick={() => {
                hapticLight();
                setCategory(c.key);
              }}
              className="shrink-0 min-h-[36px] px-3 rounded-full text-xs font-medium flex items-center gap-1 cursor-pointer transition border"
              style={{
                background: active ? 'var(--text)' : 'var(--surface)',
                color: active ? 'var(--bg)' : 'var(--text-2)',
                borderColor: active ? 'var(--text)' : 'var(--border)',
              }}
            >
              <span>
                {c.emoji} {c.label}
              </span>
              {unread > 0 && (
                <span
                  className="px-1.5 rounded-full text-[11px] font-semibold"
                  style={{
                    background: active ? 'var(--accent)' : 'var(--accent-soft)',
                    color: active ? '#ffffff' : 'var(--accent-text)',
                  }}
                >
                  {unread}
                </span>
              )}
            </button>
          );
        })}
      </div>

      {/* 次级快捷栏：仅看未读 / 已收藏 / 今日推送汇总入口 */}
      <div className="flex items-center justify-between gap-2 text-xs">
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            onClick={() => setUnreadOnly((v) => !v)}
            className="px-2.5 py-1.5 rounded-xl border font-medium cursor-pointer transition"
            style={{
              background: unreadOnly ? 'var(--accent-soft)' : 'var(--surface)',
              borderColor: unreadOnly ? 'var(--accent)' : 'var(--border)',
              color: unreadOnly ? 'var(--accent-text)' : 'var(--text-2)',
            }}
          >
            仅看未读
          </button>
          <button
            type="button"
            onClick={() => setStarredOnly((v) => !v)}
            className="px-2.5 py-1.5 rounded-xl border font-medium cursor-pointer transition flex items-center gap-1"
            style={{
              background: starredOnly ? 'var(--accent-soft)' : 'var(--surface)',
              borderColor: starredOnly ? 'var(--accent)' : 'var(--border)',
              color: starredOnly ? 'var(--accent-text)' : 'var(--text-2)',
            }}
          >
            <Star className="w-3 h-3" fill={starredOnly ? 'currentColor' : 'none'} />
            已收藏 ({stats?.starred_total ?? 0})
          </button>
        </div>

        <button
          type="button"
          onClick={onJumpToRuns}
          className="font-medium cursor-pointer shrink-0"
          style={{ color: 'var(--accent)' }}
        >
          推送简报 →
        </button>
      </div>

      {/* 错误提示 */}
      {itemsQuery.error && (
        <div
          className="rounded-2xl p-4 border text-xs"
          style={{ background: 'var(--err-bg)', borderColor: 'var(--border)', color: 'var(--err-text)' }}
        >
          加载失败：{itemsQuery.error instanceof Error ? itemsQuery.error.message : '网络错误'}
        </div>
      )}

      {/* 骨架屏 */}
      {itemsQuery.isLoading && accumulated.length === 0 && (
        <div className="space-y-3">
          {[1, 2, 3, 4].map((n) => (
            <div
              key={n}
              className="rounded-2xl p-4 border space-y-2.5"
              style={{ background: 'var(--surface)', borderColor: 'var(--border-soft)' }}
            >
              <div className="h-4 w-1/3 rounded-md skeleton" />
              <div className="h-5 w-full rounded-md skeleton" />
              <div className="h-4 w-5/6 rounded-md skeleton" />
              <div className="h-4 w-2/3 rounded-md skeleton" />
            </div>
          ))}
        </div>
      )}

      {/* 空状态 */}
      {!itemsQuery.isLoading && accumulated.length === 0 && !itemsQuery.error && (
        <div className="text-center py-14 space-y-2">
          <div className="text-3xl opacity-50">◇</div>
          <div className="font-editorial text-base font-semibold">当前筛选下暂无内容</div>
          <p className="text-xs" style={{ color: 'var(--text-3)' }}>
            可以切换分类、取消“仅看未读”，或前往「信息源」手动抓取入池
          </p>
        </div>
      )}

      {/* 信息流多形态卡片 */}
      <div className="space-y-3">
        {accumulated.map((item) => {
          const cs = getCategoryMeta(item.category);

          // 提醒类使用紧凑高亮卡片
          if (item.category === 'reminder') {
            return (
              <article
                key={item.id}
                onClick={() => onOpenItem(item.id)}
                className="relative overflow-hidden rounded-2xl p-3.5 border cursor-pointer transition active:scale-[0.99]"
                style={{
                  background: 'var(--cat-reminder-bg)',
                  borderColor: 'var(--border)',
                  opacity: item.is_read ? 0.65 : 1,
                }}
              >
                <div
                  className="absolute top-0 left-0 bottom-0 w-1"
                  style={{ background: 'var(--cat-reminder-bar)' }}
                />
                <div className="pl-2 flex items-start justify-between gap-2">
                  <div className="space-y-1 min-w-0">
                    <div className="text-sm font-semibold leading-snug">{item.title}</div>
                    {item.summary && (
                      <p className="text-xs leading-relaxed line-clamp-2" style={{ color: 'var(--text-2)' }}>
                        {item.summary}
                      </p>
                    )}
                  </div>
                  <span className="text-xs shrink-0" style={{ color: 'var(--text-3)' }}>
                    {formatRelativeTime(item.published_at || item.fetched_at)}
                  </span>
                </div>
              </article>
            );
          }

          const sourceNames =
            item.sources.length > 0
              ? item.sources.map((s) => s.name).join(' + ')
              : item.author || cs.label;

          return (
            <article
              key={item.id}
              onClick={() => onOpenItem(item.id)}
              className="relative overflow-hidden rounded-2xl p-3.5 sm:p-4 border cursor-pointer transition active:scale-[0.995]"
              style={{
                background: 'var(--surface)',
                borderColor: 'var(--border-soft)',
                boxShadow: 'var(--shadow-card)',
                opacity: item.is_read ? 0.66 : 1,
              }}
            >
              <div
                className="absolute top-0 left-0 bottom-0 w-1"
                style={{ background: cs.barVar }}
              />

              {/* 卡片顶栏：来源 + 跨源合并 + 未读点 + AI 分 + 时间 */}
              <div className="flex items-center justify-between gap-2 pl-1.5 mb-2">
                <div className="flex items-center gap-1.5 min-w-0">
                  <span
                    className="w-6 h-6 rounded-lg flex items-center justify-center text-xs shrink-0"
                    style={{ background: cs.bgVar }}
                  >
                    {cs.emoji}
                  </span>
                  <span className="text-xs font-medium truncate" style={{ color: 'var(--text-2)' }}>
                    {sourceNames}
                  </span>
                  {item.merged_count > 1 && (
                    <span
                      className="shrink-0 text-[11px] px-1.5 py-0.5 rounded-md font-medium"
                      style={{ background: 'var(--surface-2)', color: 'var(--text-2)' }}
                    >
                      {item.merged_count}源合并
                    </span>
                  )}
                  {!item.is_read && (
                    <span
                      className="w-1.5 h-1.5 rounded-full shrink-0"
                      style={{ background: 'var(--accent)' }}
                    />
                  )}
                </div>

                <div className="flex items-center gap-1.5 shrink-0">
                  {item.ai_score !== null && item.ai_score !== undefined && (
                    <span
                      className="text-[11px] px-1.5 py-0.5 rounded-md font-mono font-semibold"
                      style={{ background: 'var(--score-bg)', color: 'var(--score-text)' }}
                    >
                      ★ {item.ai_score.toFixed(1)}
                    </span>
                  )}
                  <span className="text-xs" style={{ color: 'var(--text-3)' }}>
                    {formatRelativeTime(item.published_at || item.fetched_at)}
                  </span>
                </div>
              </div>

              {/* 标题 */}
              <h3 className="font-editorial text-[15.5px] sm:text-base font-bold leading-snug pl-1.5 mb-1.5 line-clamp-2">
                {item.title}
              </h3>

              {/* 摘要 */}
              {item.summary && (
                <p
                  className="text-[13px] leading-relaxed pl-1.5 mb-2.5 line-clamp-3"
                  style={{ color: 'var(--text-2)' }}
                >
                  {item.summary}
                </p>
              )}

              {/* 播客音频预览条 */}
              {item.category === 'podcast' && (
                <div
                  className="ml-1.5 mb-2.5 px-3 py-2 rounded-xl flex items-center gap-2.5"
                  style={{ background: 'var(--cat-podcast-bg)' }}
                >
                  <span
                    className="w-7 h-7 rounded-full flex items-center justify-center shrink-0"
                    style={{ background: 'var(--cat-podcast-bar)', color: '#ffffff' }}
                  >
                    <Headphones className="w-3.5 h-3.5" />
                  </span>
                  <div className="flex-1 min-w-0 text-xs truncate" style={{ color: 'var(--text)' }}>
                    点击进入播客精听 · 原声 / 译文 / 词汇
                  </div>
                  {item.audio_meta?.duration_sec ? (
                    <span className="text-xs font-mono shrink-0" style={{ color: 'var(--text-2)' }}>
                      {formatDuration(item.audio_meta.duration_sec)}
                    </span>
                  ) : null}
                </div>
              )}

              {/* 底部标签 + 常显大热区收藏按钮 */}
              <div className="flex items-center justify-between gap-2 pl-1.5">
                <div className="flex flex-wrap gap-1 min-w-0">
                  {item.status === 'passed' && (
                    <span
                      className="text-[11px] px-2 py-0.5 rounded-md font-medium"
                      style={{ background: 'var(--surface-2)', color: 'var(--text-3)' }}
                    >
                      未入选
                    </span>
                  )}
                  {(item.ai_tags || []).slice(0, 3).map((tag) => (
                    <span
                      key={tag}
                      className="text-[11px] px-2 py-0.5 rounded-md font-medium"
                      style={{ background: 'var(--accent-soft)', color: 'var(--accent-text)' }}
                    >
                      {tag}
                    </span>
                  ))}
                </div>

                <button
                  type="button"
                  aria-label={item.is_starred ? '取消收藏' : '收藏'}
                  onClick={(e) => {
                    e.stopPropagation();
                    hapticLight();
                    starMutation.mutate({ id: item.id, is_starred: !item.is_starred });
                  }}
                  className="w-11 h-11 -mr-2 -my-2 flex items-center justify-center rounded-xl cursor-pointer shrink-0"
                  style={{ color: item.is_starred ? 'var(--accent)' : 'var(--text-3)' }}
                >
                  <Star className="w-4 h-4" fill={item.is_starred ? 'currentColor' : 'none'} />
                </button>
              </div>
            </article>
          );
        })}
      </div>

      {/* 加载更多 */}
      {hasMore && (
        <div className="pt-2 text-center">
          <button
            type="button"
            disabled={itemsQuery.isFetching}
            onClick={() => setPage((p) => p + 1)}
            className="px-6 py-2.5 rounded-full text-xs font-medium border cursor-pointer disabled:opacity-60"
            style={{ background: 'var(--surface)', borderColor: 'var(--border)', color: 'var(--text-2)' }}
          >
            {itemsQuery.isFetching
              ? '加载中…'
              : `加载更多（已显示 ${accumulated.length} / ${totalCount}）`}
          </button>
        </div>
      )}
    </div>
  );
}
