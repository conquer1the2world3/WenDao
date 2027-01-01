import { useMemo, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Pencil, Play, Plus, RefreshCw, Trash2 } from 'lucide-react';
import { api } from '../lib/api';
import { CATEGORY_LIST, formatRelativeTime, getCategoryMeta } from '../lib/categories';
import { hapticLight } from '../lib/telegram';
import type { ContentCategory, ProviderType, Source, SourcePreset } from '../types/api';
import { BottomSheet } from './BottomSheet';
import {
  inferCategoryForProvider,
  parseSmartValue,
  SourceConfigFields,
  splitSourceConfig,
  type ExtraKvItem,
} from './SourceConfigFields';
import { useTasks } from './TaskContext';
import { useToast } from './Toast';

const PROVIDER_OPTIONS: Array<{ value: ProviderType; label: string }> = [
  { value: 'rss', label: 'RSS / RSSHub' },
  { value: 'folo', label: 'Folo 时间线' },
  { value: 'lingowhale', label: '语鲸日报' },
  { value: 'zhihu', label: '知乎热榜' },
  { value: 'reminder', label: '定时提醒' },
  { value: 'weather', label: '天气预报' },
  { value: 'stock', label: '股票行情' },
  { value: 'custom', label: '自定义文本' },
];

const CRON_PRESETS: Array<{ label: string; value: string }> = [
  { label: '每天 07:50', value: '50 7 * * *' },
  { label: '每 30 分钟', value: '*/30 * * * *' },
  { label: '每 2 小时', value: '0 */2 * * *' },
  { label: '每 6 小时', value: '0 */6 * * *' },
  { label: '仅随推送', value: '' },
];

export function SourcesTab() {
  const queryClient = useQueryClient();
  const { toast } = useToast();
  const { runningSourceFetches, nowMs, fetchSourceNow } = useTasks();

  const [catFilter, setCatFilter] = useState<string>('all');
  const [sheetOpen, setSheetOpen] = useState(false);
  const [editing, setEditing] = useState<Source | null>(null);

  // Interactive form states (no raw JSON!)
  const [name, setName] = useState('');
  const [provider, setProvider] = useState<ProviderType>('rss');
  const [category, setCategory] = useState<ContentCategory>('news');
  const [fetchCron, setFetchCron] = useState('0 */2 * * *');
  const [fetchConfig, setFetchConfig] = useState<Record<string, unknown>>({ rss_limit: 15 });
  const [extraKv, setExtraKv] = useState<ExtraKvItem[]>([]);
  const [presetSearch, setPresetSearch] = useState('');

  const sourcesQuery = useQuery({
    queryKey: ['sources'],
    queryFn: () => api.listSources(),
  });

  const presetsQuery = useQuery({
    queryKey: ['source-presets', presetSearch],
    queryFn: () => api.getSourcePresets({ q: presetSearch.trim() || undefined }),
    enabled: sheetOpen && !editing,
  });

  const toggleMutation = useMutation({
    mutationFn: (src: Source) => api.updateSource(src.id, { enabled: !src.enabled }),
    onSuccess: (updated) => {
      queryClient.invalidateQueries({ queryKey: ['sources'] });
      queryClient.invalidateQueries({ queryKey: ['items-stats'] });
      toast(`${updated.name} 已${updated.enabled ? '启用' : '暂停'}`);
    },
    onError: (e) => toast(e instanceof Error ? e.message : '更新失败', 'error'),
  });

  const saveMutation = useMutation({
    mutationFn: async () => {
      const mergedConfig: Record<string, unknown> = { ...fetchConfig };
      for (const row of extraKv) {
        const k = row.key.trim();
        if (!k) continue;
        mergedConfig[k] = parseSmartValue(row.value);
      }

      if (provider === 'rss' && !mergedConfig.feed_url && !mergedConfig.rsshub_route) {
        throw new Error('请填写 RSS Feed 地址或 RSSHub 路由');
      }

      const payload = {
        name: name.trim(),
        provider,
        category,
        fetch_cron: fetchCron.trim() || null,
        fetch_config: mergedConfig,
      };
      if (editing) {
        return api.updateSource(editing.id, payload);
      }
      return api.createSource({ ...payload, enabled: true });
    },
    onSuccess: (saved) => {
      queryClient.invalidateQueries({ queryKey: ['sources'] });
      queryClient.invalidateQueries({ queryKey: ['items-stats'] });
      setSheetOpen(false);
      toast(editing ? `已更新「${saved.name}」` : `已创建信息源「${saved.name}」`, 'success');
    },
    onError: (e) => toast(e instanceof Error ? e.message : '保存失败', 'error'),
  });

  const deleteMutation = useMutation({
    mutationFn: (src: Source) => api.deleteSource(src.id, false),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['sources'] });
      queryClient.invalidateQueries({ queryKey: ['items-stats'] });
      toast('已删除信息源（历史条目已保留）');
    },
    onError: (e) => toast(e instanceof Error ? e.message : '删除失败', 'error'),
  });

  const sources = sourcesQuery.data?.items || [];
  const filtered = useMemo(
    () => sources.filter((s) => catFilter === 'all' || s.category === catFilter),
    [sources, catFilter]
  );

  const catCounts = useMemo(() => {
    const map: Record<string, number> = {};
    for (const s of sources) map[s.category] = (map[s.category] || 0) + 1;
    return map;
  }, [sources]);

  function openCreate() {
    setEditing(null);
    setName('');
    setProvider('rss');
    setCategory('news');
    setFetchCron('0 */2 * * *');
    setFetchConfig({ rss_limit: 15, extract_full_text: false });
    setExtraKv([]);
    setPresetSearch('');
    setSheetOpen(true);
  }

  function openEdit(src: Source) {
    const { managed, extra } = splitSourceConfig(src.provider, src.fetch_config || {});
    setEditing(src);
    setName(src.name);
    setProvider(src.provider);
    setCategory(src.category);
    setFetchCron(src.fetch_cron || '');
    setFetchConfig(managed);
    setExtraKv(extra);
    setSheetOpen(true);
  }

  function handleProviderChange(nextProvider: ProviderType) {
    setProvider(nextProvider);
    if (!editing) {
      const defaults: Record<ProviderType, Record<string, unknown>> = {
        rss: { rss_limit: 15, extract_full_text: false },
        folo: { folo_view: 'articles', folo_limit: 10, unread_only: true },
        lingowhale: { lingowhale_limit: 1, include_detail: true, lingowhale_fetch_full_text: false },
        zhihu: {},
        reminder: { message: '' },
        weather: { city: 'Shanghai' },
        stock: { symbol: 'AAPL' },
        custom: { message: '' },
      };
      const nextCfg = defaults[nextProvider] || {};
      setFetchConfig(nextCfg);
      setExtraKv([]);
      setCategory(inferCategoryForProvider(nextProvider, nextCfg));
    } else {
      // Combine current managed + extra, then re-split for the new provider
      const combined: Record<string, unknown> = { ...fetchConfig };
      for (const row of extraKv) {
        const k = row.key.trim();
        if (k) combined[k] = parseSmartValue(row.value);
      }
      const { managed, extra } = splitSourceConfig(nextProvider, combined);
      setFetchConfig(managed);
      setExtraKv(extra);
    }
  }

  function applyPreset(p: SourcePreset) {
    const { managed, extra } = splitSourceConfig(p.provider, p.fetch_config || {});
    setName(p.name);
    setProvider(p.provider);
    setCategory(p.category);
    setFetchCron(p.fetch_cron || '');
    setFetchConfig(managed);
    setExtraKv(extra);
    toast(`已套用预设：${p.name}`);
  }

  return (
    <div className="px-3.5 sm:px-5 pt-3 pb-6 space-y-3.5">
      {/* 头部 */}
      <div className="flex items-center justify-between gap-2">
        <div>
          <h2 className="font-editorial text-xl font-bold">信息源采集</h2>
          <p className="text-xs mt-0.5" style={{ color: 'var(--text-3)' }}>
            共 {sources.length} 个源 · 启用 {sources.filter((s) => s.enabled).length} 个（仅管抓取入池）
          </p>
        </div>
        <button
          type="button"
          onClick={openCreate}
          className="min-h-[40px] px-3.5 rounded-xl text-xs font-semibold flex items-center gap-1 cursor-pointer"
          style={{ background: 'var(--accent)', color: '#ffffff' }}
        >
          <Plus className="w-4 h-4" />
          添加源
        </button>
      </div>

      {/* 按分类过滤 */}
      <div className="flex items-center gap-1.5 overflow-x-auto no-scrollbar py-0.5 text-xs">
        <button
          type="button"
          onClick={() => setCatFilter('all')}
          className="shrink-0 px-3 py-1.5 rounded-full border font-medium cursor-pointer"
          style={{
            background: catFilter === 'all' ? 'var(--text)' : 'var(--surface)',
            color: catFilter === 'all' ? 'var(--bg)' : 'var(--text-2)',
            borderColor: catFilter === 'all' ? 'var(--text)' : 'var(--border)',
          }}
        >
          全部 ({sources.length})
        </button>
        {CATEGORY_LIST.filter((c) => (catCounts[c.key] || 0) > 0).map((c) => {
          const active = catFilter === c.key;
          return (
            <button
              key={c.key}
              type="button"
              onClick={() => setCatFilter(c.key)}
              className="shrink-0 px-3 py-1.5 rounded-full border font-medium cursor-pointer"
              style={{
                background: active ? 'var(--text)' : 'var(--surface)',
                color: active ? 'var(--bg)' : 'var(--text-2)',
                borderColor: active ? 'var(--text)' : 'var(--border)',
              }}
            >
              {c.emoji} {c.label} ({catCounts[c.key]})
            </button>
          );
        })}
      </div>

      {sourcesQuery.isLoading && (
        <div className="space-y-2.5">
          {[1, 2, 3].map((i) => (
            <div key={i} className="h-28 rounded-2xl skeleton" />
          ))}
        </div>
      )}

      {/* 信息源卡片列表 */}
      <div className="space-y-2.5">
        {filtered.map((src) => {
          const cs = getCategoryMeta(src.category);
          const isErr = src.last_status && src.last_status !== 'ok' && src.last_status !== 'success';
          const startedAt = runningSourceFetches[src.id];
          const isFetching = Boolean(startedAt);
          const elapsedSec = startedAt ? Math.max(0, Math.floor((nowMs - startedAt) / 1000)) : 0;
          return (
            <div
              key={src.id}
              className="rounded-2xl p-3.5 border space-y-2.5"
              style={{
                background: 'var(--surface)',
                borderColor: 'var(--border-soft)',
                boxShadow: 'var(--shadow-card)',
                opacity: src.enabled ? 1 : 0.62,
              }}
            >
              <div className="flex items-start justify-between gap-2">
                <div className="flex items-center gap-2.5 min-w-0">
                  <span
                    className="w-10 h-10 rounded-xl flex items-center justify-center text-lg shrink-0"
                    style={{ background: cs.bgVar }}
                  >
                    {cs.emoji}
                  </span>
                  <div className="min-w-0">
                    <div className="text-sm font-semibold truncate">{src.name}</div>
                    <div className="text-xs font-mono mt-0.5 truncate" style={{ color: 'var(--text-3)' }}>
                      {src.provider} → {cs.label}
                      {src.fetch_cron ? ` · ${src.fetch_cron}` : ''}
                    </div>
                  </div>
                </div>

                {/* 启停开关 */}
                <button
                  type="button"
                  aria-label="启停信息源"
                  onClick={() => {
                    hapticLight();
                    toggleMutation.mutate(src);
                  }}
                  className="w-11 h-6 rounded-full p-0.5 cursor-pointer shrink-0 flex items-center transition"
                  style={{
                    background: src.enabled ? 'var(--accent)' : 'var(--border)',
                    justifyContent: src.enabled ? 'flex-end' : 'flex-start',
                  }}
                >
                  <span className="w-5 h-5 rounded-full bg-white shadow" />
                </button>
              </div>

              {src.last_error && (
                <div
                  className="text-xs px-2.5 py-1.5 rounded-xl break-words"
                  style={{ background: 'var(--err-bg)', color: 'var(--err-text)' }}
                >
                  {src.last_error}
                </div>
              )}

              <div
                className="flex items-center justify-between gap-2 pt-2 border-t text-xs"
                style={{ borderColor: 'var(--border-soft)' }}
              >
                <span
                  className="px-2 py-0.5 rounded-md font-medium truncate"
                  style={{
                    background: isErr ? 'var(--err-bg)' : 'var(--ok-bg)',
                    color: isErr ? 'var(--err-text)' : 'var(--ok-text)',
                  }}
                >
                  {src.last_fetched_at
                    ? `${formatRelativeTime(src.last_fetched_at)} · ${src.last_fetched_count}条`
                    : '尚未抓取'}
                </span>

                <div className="flex items-center gap-1.5 shrink-0">
                  <button
                    type="button"
                    disabled={isFetching}
                    onClick={() => {
                      hapticLight();
                      fetchSourceNow(src);
                    }}
                    className="px-2.5 py-1.5 rounded-lg font-medium flex items-center gap-1 cursor-pointer disabled:opacity-70 disabled:cursor-wait"
                    style={{ background: 'var(--surface-2)', color: 'var(--text)' }}
                  >
                    {isFetching ? (
                      <RefreshCw className="w-3.5 h-3.5 animate-spin" />
                    ) : (
                      <Play className="w-3 h-3" />
                    )}
                    {isFetching ? `抓取中${elapsedSec > 0 ? ` ${elapsedSec}s` : '…'}` : '抓取'}
                  </button>
                  <button
                    type="button"
                    aria-label="编辑"
                    onClick={() => openEdit(src)}
                    className="w-8 h-8 rounded-lg border flex items-center justify-center cursor-pointer"
                    style={{ borderColor: 'var(--border)', color: 'var(--text-2)' }}
                  >
                    <Pencil className="w-3.5 h-3.5" />
                  </button>
                  <button
                    type="button"
                    aria-label="删除"
                    onClick={() => {
                      if (window.confirm(`确定删除信息源「${src.name}」吗？（已沉淀的历史条目会保留）`)) {
                        deleteMutation.mutate(src);
                      }
                    }}
                    className="w-8 h-8 rounded-lg border flex items-center justify-center cursor-pointer"
                    style={{ borderColor: 'var(--border)', color: 'var(--err-text)' }}
                  >
                    <Trash2 className="w-3.5 h-3.5" />
                  </button>
                </div>
              </div>
            </div>
          );
        })}
      </div>

      {/* 添加 / 编辑 Bottom Sheet（全交互式表单） */}
      <BottomSheet
        open={sheetOpen}
        onClose={() => setSheetOpen(false)}
        title={editing ? `编辑 · ${editing.name}` : '添加信息源'}
      >
        <div className="space-y-3.5 text-xs">
          {/* 预设库（新建模式） */}
          {!editing && (
            <div className="space-y-2">
              <span className="block font-semibold" style={{ color: 'var(--text-2)' }}>
                发现精选预设（点选自动填充）
              </span>
              <input
                type="text"
                value={presetSearch}
                onChange={(e) => setPresetSearch(e.target.value)}
                placeholder="筛选预设，如 AI、知乎、HN、播客…"
                className="w-full px-3 py-2 rounded-xl border outline-none"
                style={{ background: 'var(--bg)', borderColor: 'var(--border)', color: 'var(--text)' }}
              />
              <div className="flex gap-1.5 overflow-x-auto no-scrollbar py-0.5">
                {(presetsQuery.data?.items || []).slice(0, 12).map((p) => {
                  const cs = getCategoryMeta(p.category);
                  return (
                    <button
                      key={p.id}
                      type="button"
                      onClick={() => applyPreset(p)}
                      className="shrink-0 px-3 py-1.5 rounded-xl border cursor-pointer font-medium"
                      style={{
                        background: 'var(--surface-2)',
                        borderColor: 'var(--border)',
                        color: 'var(--text)',
                      }}
                    >
                      {cs.emoji} {p.name}
                    </button>
                  );
                })}
              </div>
            </div>
          )}

          <div>
            <label className="block mb-1 font-medium" style={{ color: 'var(--text-2)' }}>
              信息源名称
            </label>
            <input
              type="text"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="例如：Hacker News 精选"
              className="w-full px-3 py-2.5 rounded-xl border outline-none"
              style={{ background: 'var(--bg)', borderColor: 'var(--border)', color: 'var(--text)' }}
            />
          </div>

          <div className="grid grid-cols-2 gap-2.5">
            <div>
              <label className="block mb-1 font-medium" style={{ color: 'var(--text-2)' }}>
                采集适配器
              </label>
              <select
                value={provider}
                onChange={(e) => handleProviderChange(e.target.value as ProviderType)}
                className="w-full px-3 py-2.5 rounded-xl border"
                style={{ background: 'var(--bg)', borderColor: 'var(--border)', color: 'var(--text)' }}
              >
                {PROVIDER_OPTIONS.map((p) => (
                  <option key={p.value} value={p.value}>
                    {p.label}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="block mb-1 font-medium" style={{ color: 'var(--text-2)' }}>
                归属分类
              </label>
              <select
                value={category}
                onChange={(e) => setCategory(e.target.value as ContentCategory)}
                className="w-full px-3 py-2.5 rounded-xl border"
                style={{ background: 'var(--bg)', borderColor: 'var(--border)', color: 'var(--text)' }}
              >
                {CATEGORY_LIST.map((c) => (
                  <option key={c.key} value={c.key}>
                    {c.emoji} {c.label}
                  </option>
                ))}
              </select>
            </div>
          </div>

          {/* 按适配器动态渲染的专属交互式配置表单 */}
          <div
            className="pt-2.5 border-t space-y-2"
            style={{ borderColor: 'var(--border-soft)' }}
          >
            <div className="font-semibold" style={{ color: 'var(--text-2)' }}>
              采集参数配置
            </div>
            <SourceConfigFields
              provider={provider}
              config={fetchConfig}
              onChange={setFetchConfig}
              extraKv={extraKv}
              onExtraKvChange={setExtraKv}
              onSuggestCategory={(cat) => {
                if (!editing) setCategory(cat);
              }}
            />
          </div>

          {/* 定时抓取频率（快捷胶囊 + Cron 输入） */}
          <div
            className="pt-2.5 border-t space-y-2"
            style={{ borderColor: 'var(--border-soft)' }}
          >
            <label className="block font-medium" style={{ color: 'var(--text-2)' }}>
              定时抓取频率
            </label>
            <div className="flex flex-wrap gap-1.5">
              {CRON_PRESETS.map((cp) => {
                const active = fetchCron.trim() === cp.value;
                return (
                  <button
                    key={cp.label}
                    type="button"
                    onClick={() => setFetchCron(cp.value)}
                    className="px-2.5 py-1.5 rounded-xl border text-xs font-medium cursor-pointer transition"
                    style={{
                      background: active ? 'var(--accent-soft)' : 'var(--bg)',
                      borderColor: active ? 'var(--accent)' : 'var(--border)',
                      color: active ? 'var(--accent-text)' : 'var(--text-2)',
                    }}
                  >
                    {cp.label}
                  </button>
                );
              })}
            </div>
            <input
              type="text"
              value={fetchCron}
              onChange={(e) => setFetchCron(e.target.value)}
              placeholder="Cron 表达式（留空则仅在推送规则或手动抓取时触发）"
              className="w-full px-3 py-2 rounded-xl border font-mono outline-none"
              style={{ background: 'var(--bg)', borderColor: 'var(--border)', color: 'var(--text)' }}
            />
          </div>

          <button
            type="button"
            disabled={!name.trim() || saveMutation.isPending}
            onClick={() => saveMutation.mutate()}
            className="w-full py-3 rounded-xl text-sm font-semibold cursor-pointer disabled:opacity-50"
            style={{ background: 'var(--accent)', color: '#ffffff' }}
          >
            {saveMutation.isPending ? '保存中…' : editing ? '保存修改' : '创建信息源'}
          </button>
        </div>
      </BottomSheet>
    </div>
  );
}
