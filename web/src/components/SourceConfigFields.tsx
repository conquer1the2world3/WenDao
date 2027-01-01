import { Plus, Trash2 } from 'lucide-react';
import type { ContentCategory, ProviderType } from '../types/api';

/** Known interactive keys managed by dedicated controls per provider */
const MANAGED_KEYS_BY_PROVIDER: Record<ProviderType, string[]> = {
  rss: ['feed_url', 'rsshub_route', 'rss_limit', 'extract_full_text'],
  folo: ['folo_view', 'folo_limit', 'unread_only', 'folo_token'],
  lingowhale: [
    'lingowhale_limit',
    'include_detail',
    'lingowhale_fetch_full_text',
    'lingowhale_detail_max',
    'lingowhale_page_size',
    'lingowhale_max_pages',
    'user_id',
  ],
  zhihu: [],
  reminder: ['message'],
  weather: ['city'],
  stock: ['symbol'],
  custom: ['message', 'content'],
};

const FOLO_VIEW_OPTIONS: Array<{ value: string; label: string; defaultCategory: ContentCategory }> = [
  { value: 'articles', label: '文章 (articles)', defaultCategory: 'article' },
  { value: 'social', label: '社媒动态 (social)', defaultCategory: 'news' },
  { value: 'audios', label: '播客音频 (audios)', defaultCategory: 'podcast' },
  { value: 'videos', label: '视频 (videos)', defaultCategory: 'media' },
  { value: 'pictures', label: '图片 (pictures)', defaultCategory: 'media' },
  { value: 'notifications', label: '通知 (notifications)', defaultCategory: 'news' },
  { value: 'all', label: '全部视图 (all)', defaultCategory: 'news' },
];

export function inferCategoryForProvider(
  provider: ProviderType,
  config: Record<string, unknown>
): ContentCategory {
  if (provider === 'folo') {
    const view = String(config.folo_view || 'articles').toLowerCase();
    const matched = FOLO_VIEW_OPTIONS.find((v) => v.value === view);
    return matched ? matched.defaultCategory : 'article';
  }
  if (provider === 'reminder') return 'reminder';
  if (provider === 'weather') return 'weather';
  if (provider === 'stock') return 'stock';
  if (provider === 'custom') return 'custom';
  return 'news';
}

export function normalizeFoloViewValue(raw: unknown): string {
  const v = String(raw ?? 'articles').toLowerCase().trim();
  if (v === '0' || v === 'article') return 'articles';
  if (v === '1' || v === 'social_media' || v === 'socialmedia') return 'social';
  if (v === '2' || v === 'image' || v === 'images') return 'pictures';
  if (v === '3' || v === 'video') return 'videos';
  if (v === '4' || v === 'audio') return 'audios';
  if (v === '5' || v === 'notification') return 'notifications';
  if (v === '-1') return 'all';
  return FOLO_VIEW_OPTIONS.some((o) => o.value === v) ? v : 'articles';
}

function ToggleRow({
  label,
  hint,
  checked,
  onChange,
}: {
  label: string;
  hint?: string;
  checked: boolean;
  onChange: (next: boolean) => void;
}) {
  return (
    <div
      className="flex items-center justify-between gap-3 py-2 px-3 rounded-xl border"
      style={{ background: 'var(--bg)', borderColor: 'var(--border-soft)' }}
    >
      <div className="min-w-0">
        <div className="text-xs font-medium" style={{ color: 'var(--text)' }}>
          {label}
        </div>
        {hint && (
          <div className="text-[11px] mt-0.5 leading-snug" style={{ color: 'var(--text-3)' }}>
            {hint}
          </div>
        )}
      </div>
      <button
        type="button"
        role="switch"
        aria-checked={checked}
        onClick={() => onChange(!checked)}
        className="w-11 h-6 rounded-full p-0.5 cursor-pointer shrink-0 flex items-center transition"
        style={{
          background: checked ? 'var(--accent)' : 'var(--border)',
          justifyContent: checked ? 'flex-end' : 'flex-start',
        }}
      >
        <span className="w-5 h-5 rounded-full bg-white shadow" />
      </button>
    </div>
  );
}

interface ExtraKvItem {
  id: string;
  key: string;
  value: string;
}

export function splitSourceConfig(
  provider: ProviderType,
  config: Record<string, unknown>
): { managed: Record<string, unknown>; extra: ExtraKvItem[] } {
  const managedKeys = new Set(MANAGED_KEYS_BY_PROVIDER[provider] || []);
  const managed: Record<string, unknown> = {};
  const extra: ExtraKvItem[] = [];
  let idx = 0;
  for (const [k, v] of Object.entries(config || {})) {
    if (managedKeys.has(k)) {
      managed[k] = v;
    } else {
      extra.push({
        id: `kv-${idx++}-${k}`,
        key: k,
        value: typeof v === 'string' ? v : JSON.stringify(v),
      });
    }
  }
  return { managed, extra };
}

export function parseSmartValue(raw: string): unknown {
  const t = raw.trim();
  if (t === 'true') return true;
  if (t === 'false') return false;
  if (t !== '' && !Number.isNaN(Number(t)) && /^-?\d+(\.\d+)?$/.test(t)) {
    return Number(t);
  }
  return raw;
}

interface SourceConfigFieldsProps {
  provider: ProviderType;
  config: Record<string, unknown>;
  onChange: (next: Record<string, unknown>) => void;
  extraKv: ExtraKvItem[];
  onExtraKvChange: (next: ExtraKvItem[]) => void;
  onSuggestCategory?: (cat: ContentCategory) => void;
}

export type { ExtraKvItem };

export function SourceConfigFields({
  provider,
  config,
  onChange,
  extraKv,
  onExtraKvChange,
  onSuggestCategory,
}: SourceConfigFieldsProps) {
  function setField(key: string, value: unknown) {
    const next = { ...config };
    if (value === undefined || value === '') {
      delete next[key];
    } else {
      next[key] = value;
    }
    onChange(next);
  }

  return (
    <div className="space-y-3">
      {/* ==================== RSS ==================== */}
      {provider === 'rss' && (
        <div className="space-y-2.5">
          <div>
            <label className="block mb-1 font-medium" style={{ color: 'var(--text-2)' }}>
              RSS Feed 地址
            </label>
            <input
              type="url"
              value={String(config.feed_url ?? '')}
              onChange={(e) => setField('feed_url', e.target.value)}
              placeholder="https://hnrss.org/frontpage"
              className="w-full px-3 py-2.5 rounded-xl border font-mono outline-none"
              style={{ background: 'var(--bg)', borderColor: 'var(--border)', color: 'var(--text)' }}
            />
          </div>

          <div>
            <label className="block mb-1 font-medium" style={{ color: 'var(--text-2)' }}>
              或 RSSHub 路由（选填，留空 Feed 地址时生效）
            </label>
            <input
              type="text"
              value={String(config.rsshub_route ?? '')}
              onChange={(e) => setField('rsshub_route', e.target.value)}
              placeholder="例如：v2ex/topics/hot"
              className="w-full px-3 py-2.5 rounded-xl border font-mono outline-none"
              style={{ background: 'var(--bg)', borderColor: 'var(--border)', color: 'var(--text)' }}
            />
          </div>

          <div className="grid grid-cols-2 gap-2.5 items-end">
            <div>
              <label className="block mb-1 font-medium" style={{ color: 'var(--text-2)' }}>
                单次抓取上限 (1–50)
              </label>
              <input
                type="number"
                min={1}
                max={50}
                value={config.rss_limit !== undefined ? String(config.rss_limit) : '15'}
                onChange={(e) => {
                  const n = Number(e.target.value);
                  setField('rss_limit', Number.isFinite(n) && n > 0 ? Math.min(50, Math.max(1, n)) : 15);
                }}
                className="w-full px-3 py-2 rounded-xl border outline-none"
                style={{ background: 'var(--bg)', borderColor: 'var(--border)', color: 'var(--text)' }}
              />
            </div>
            <div className="text-[11px] pb-2" style={{ color: 'var(--text-3)' }}>
              Feed 地址优先于 RSSHub 路由
            </div>
          </div>

          <ToggleRow
            label="自动抽取原文全文"
            hint="对仅含简短摘要的 RSS 抓取目标网页正文，适合深度文章源"
            checked={Boolean(config.extract_full_text)}
            onChange={(v) => setField('extract_full_text', v)}
          />
        </div>
      )}

      {/* ==================== Folo ==================== */}
      {provider === 'folo' && (
        <div className="space-y-2.5">
          <div className="grid grid-cols-2 gap-2.5">
            <div>
              <label className="block mb-1 font-medium" style={{ color: 'var(--text-2)' }}>
                Folo 视图类型
              </label>
              <select
                value={normalizeFoloViewValue(config.folo_view)}
                onChange={(e) => {
                  const view = e.target.value;
                  setField('folo_view', view);
                  const matched = FOLO_VIEW_OPTIONS.find((o) => o.value === view);
                  if (matched && onSuggestCategory) onSuggestCategory(matched.defaultCategory);
                }}
                className="w-full px-3 py-2.5 rounded-xl border"
                style={{ background: 'var(--bg)', borderColor: 'var(--border)', color: 'var(--text)' }}
              >
                {FOLO_VIEW_OPTIONS.map((opt) => (
                  <option key={opt.value} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="block mb-1 font-medium" style={{ color: 'var(--text-2)' }}>
                单次抓取条数
              </label>
              <input
                type="number"
                min={1}
                max={50}
                value={config.folo_limit !== undefined ? String(config.folo_limit) : '10'}
                onChange={(e) => {
                  const n = Number(e.target.value);
                  setField('folo_limit', Number.isFinite(n) && n > 0 ? Math.min(50, Math.max(1, n)) : 10);
                }}
                className="w-full px-3 py-2.5 rounded-xl border outline-none"
                style={{ background: 'var(--bg)', borderColor: 'var(--border)', color: 'var(--text)' }}
              />
            </div>
          </div>

          <ToggleRow
            label="仅抓取未读条目"
            hint="关闭后将包含 Folo 中已标已读的条目"
            checked={config.unread_only !== undefined ? Boolean(config.unread_only) : true}
            onChange={(v) => setField('unread_only', v)}
          />

          <div>
            <label className="block mb-1 font-medium" style={{ color: 'var(--text-2)' }}>
              独立 Folo Token（可选，留空沿用全局 .env）
            </label>
            <input
              type="password"
              value={String(config.folo_token ?? '')}
              onChange={(e) => setField('folo_token', e.target.value)}
              placeholder="留空则使用后端全局 FOLO_TOKEN"
              className="w-full px-3 py-2.5 rounded-xl border font-mono outline-none"
              style={{ background: 'var(--bg)', borderColor: 'var(--border)', color: 'var(--text)' }}
            />
          </div>
        </div>
      )}

      {/* ==================== 语鲸日报 ==================== */}
      {provider === 'lingowhale' && (
        <div className="space-y-2.5">
          <div className="grid grid-cols-2 gap-2.5 items-end">
            <div>
              <label className="block mb-1 font-medium" style={{ color: 'var(--text-2)' }}>
                拉取日报期数（0 = 全部历史）
              </label>
              <input
                type="number"
                min={0}
                max={30}
                value={config.lingowhale_limit !== undefined ? String(config.lingowhale_limit) : '1'}
                onChange={(e) => {
                  const n = Number(e.target.value);
                  setField('lingowhale_limit', Number.isFinite(n) && n >= 0 ? Math.min(30, n) : 1);
                }}
                className="w-full px-3 py-2 rounded-xl border outline-none"
                style={{ background: 'var(--bg)', borderColor: 'var(--border)', color: 'var(--text)' }}
              />
            </div>
            <div className="text-[11px] pb-2" style={{ color: 'var(--text-3)' }}>
              日常建议填 1（仅抓最新一期）
            </div>
          </div>

          <ToggleRow
            label="拉取日报详情内容"
            hint="建议保持开启（列表接口仅有 25 字简短摘要）"
            checked={config.include_detail !== undefined ? Boolean(config.include_detail) : true}
            onChange={(v) => setField('include_detail', v)}
          />

          <ToggleRow
            label="额外抽取条目原文全文"
            hint="开启后会逐条抓取外部原文链接补全深度正文（耗时略增加）"
            checked={Boolean(config.lingowhale_fetch_full_text)}
            onChange={(v) => setField('lingowhale_fetch_full_text', v)}
          />

          <details
            className="rounded-xl p-3 border"
            style={{ background: 'var(--bg)', borderColor: 'var(--border-soft)' }}
          >
            <summary className="cursor-pointer font-medium" style={{ color: 'var(--text-2)' }}>
              分页与账号覆盖（选填）
            </summary>
            <div className="mt-2.5 space-y-2.5">
              <div className="grid grid-cols-3 gap-2">
                <div>
                  <label className="block mb-1 text-[11px]" style={{ color: 'var(--text-3)' }}>
                    详情上限
                  </label>
                  <input
                    type="number"
                    min={0}
                    max={100}
                    value={config.lingowhale_detail_max !== undefined ? String(config.lingowhale_detail_max) : ''}
                    placeholder="自动"
                    onChange={(e) =>
                      setField('lingowhale_detail_max', e.target.value ? Number(e.target.value) : undefined)
                    }
                    className="w-full px-2.5 py-2 rounded-xl border outline-none"
                    style={{ background: 'var(--surface)', borderColor: 'var(--border)', color: 'var(--text)' }}
                  />
                </div>
                <div>
                  <label className="block mb-1 text-[11px]" style={{ color: 'var(--text-3)' }}>
                    每页条数
                  </label>
                  <input
                    type="number"
                    min={1}
                    max={50}
                    value={config.lingowhale_page_size !== undefined ? String(config.lingowhale_page_size) : '20'}
                    onChange={(e) =>
                      setField('lingowhale_page_size', e.target.value ? Number(e.target.value) : undefined)
                    }
                    className="w-full px-2.5 py-2 rounded-xl border outline-none"
                    style={{ background: 'var(--surface)', borderColor: 'var(--border)', color: 'var(--text)' }}
                  />
                </div>
                <div>
                  <label className="block mb-1 text-[11px]" style={{ color: 'var(--text-3)' }}>
                    最大翻页
                  </label>
                  <input
                    type="number"
                    min={1}
                    max={100}
                    value={config.lingowhale_max_pages !== undefined ? String(config.lingowhale_max_pages) : '50'}
                    onChange={(e) =>
                      setField('lingowhale_max_pages', e.target.value ? Number(e.target.value) : undefined)
                    }
                    className="w-full px-2.5 py-2 rounded-xl border outline-none"
                    style={{ background: 'var(--surface)', borderColor: 'var(--border)', color: 'var(--text)' }}
                  />
                </div>
              </div>
              <div>
                <label className="block mb-1 text-[11px]" style={{ color: 'var(--text-3)' }}>
                  指定语鲸 user_id（留空使用全局凭证）
                </label>
                <input
                  type="text"
                  value={String(config.user_id ?? '')}
                  onChange={(e) => setField('user_id', e.target.value)}
                  placeholder="留空自动从全局 Token 解析"
                  className="w-full px-3 py-2 rounded-xl border font-mono outline-none"
                  style={{ background: 'var(--surface)', borderColor: 'var(--border)', color: 'var(--text)' }}
                />
              </div>
            </div>
          </details>
        </div>
      )}

      {/* ==================== 知乎热榜 ==================== */}
      {provider === 'zhihu' && (
        <div
          className="rounded-xl p-3 border text-xs leading-relaxed"
          style={{ background: 'var(--surface-2)', borderColor: 'var(--border-soft)', color: 'var(--text-2)' }}
        >
          知乎热榜适配器开箱即用，无需额外抓取参数；触发后自动抓取全站热榜并按 URL 去重入池。
        </div>
      )}

      {/* ==================== 提醒 ==================== */}
      {provider === 'reminder' && (
        <div>
          <label className="block mb-1 font-medium" style={{ color: 'var(--text-2)' }}>
            提醒正文内容
          </label>
          <textarea
            rows={3}
            value={String(config.message ?? '')}
            onChange={(e) => setField('message', e.target.value)}
            placeholder="例如：记得预约周六上午京东家政保洁"
            className="w-full p-3 rounded-xl border outline-none"
            style={{ background: 'var(--bg)', borderColor: 'var(--border)', color: 'var(--text)' }}
          />
        </div>
      )}

      {/* ==================== 天气 ==================== */}
      {provider === 'weather' && (
        <div>
          <label className="block mb-1 font-medium" style={{ color: 'var(--text-2)' }}>
            城市名称
          </label>
          <input
            type="text"
            value={String(config.city ?? '')}
            onChange={(e) => setField('city', e.target.value)}
            placeholder="例如：Shanghai 或 Beijing"
            className="w-full px-3 py-2.5 rounded-xl border outline-none"
            style={{ background: 'var(--bg)', borderColor: 'var(--border)', color: 'var(--text)' }}
          />
        </div>
      )}

      {/* ==================== 股票 ==================== */}
      {provider === 'stock' && (
        <div>
          <label className="block mb-1 font-medium" style={{ color: 'var(--text-2)' }}>
            股票代码 (Symbol)
          </label>
          <input
            type="text"
            value={String(config.symbol ?? '')}
            onChange={(e) => setField('symbol', e.target.value.toUpperCase())}
            placeholder="例如：AAPL、NVDA、TSLA"
            className="w-full px-3 py-2.5 rounded-xl border font-mono uppercase outline-none"
            style={{ background: 'var(--bg)', borderColor: 'var(--border)', color: 'var(--text)' }}
          />
        </div>
      )}

      {/* ==================== 自定义 ==================== */}
      {provider === 'custom' && (
        <div>
          <label className="block mb-1 font-medium" style={{ color: 'var(--text-2)' }}>
            自定义推送内容
          </label>
          <textarea
            rows={3}
            value={String(config.message ?? config.content ?? '')}
            onChange={(e) => setField('message', e.target.value)}
            placeholder="填写该自定义源每次触发时生成的固定或说明文本"
            className="w-full p-3 rounded-xl border outline-none"
            style={{ background: 'var(--bg)', borderColor: 'var(--border)', color: 'var(--text)' }}
          />
        </div>
      )}

      {/* ==================== 附加自定义参数（键值列表，替代 JSON） ==================== */}
      <details
        open={extraKv.length > 0}
        className="rounded-xl p-3 border"
        style={{ background: 'var(--bg)', borderColor: 'var(--border-soft)' }}
      >
        <summary className="cursor-pointer font-medium flex items-center justify-between" style={{ color: 'var(--text-2)' }}>
          <span>附加参数{extraKv.length > 0 ? ` (${extraKv.length})` : '（可选）'}</span>
        </summary>
        <div className="mt-2.5 space-y-2">
          {extraKv.length === 0 ? (
            <div className="text-[11px]" style={{ color: 'var(--text-3)' }}>
              如需传递其他扩展字段，可点击下方按钮逐项添加，无需手写 JSON。
            </div>
          ) : (
            extraKv.map((row) => (
              <div key={row.id} className="flex items-center gap-1.5">
                <input
                  type="text"
                  value={row.key}
                  placeholder="参数名"
                  onChange={(e) =>
                    onExtraKvChange(
                      extraKv.map((item) => (item.id === row.id ? { ...item, key: e.target.value } : item))
                    )
                  }
                  className="w-5/12 px-2.5 py-2 rounded-xl border font-mono text-xs outline-none"
                  style={{ background: 'var(--surface)', borderColor: 'var(--border)', color: 'var(--text)' }}
                />
                <input
                  type="text"
                  value={row.value}
                  placeholder="参数值"
                  onChange={(e) =>
                    onExtraKvChange(
                      extraKv.map((item) => (item.id === row.id ? { ...item, value: e.target.value } : item))
                    )
                  }
                  className="flex-1 px-2.5 py-2 rounded-xl border text-xs outline-none"
                  style={{ background: 'var(--surface)', borderColor: 'var(--border)', color: 'var(--text)' }}
                />
                <button
                  type="button"
                  aria-label="移除参数"
                  onClick={() => onExtraKvChange(extraKv.filter((item) => item.id !== row.id))}
                  className="w-9 h-9 rounded-xl border flex items-center justify-center shrink-0 cursor-pointer"
                  style={{ borderColor: 'var(--border)', color: 'var(--err-text)' }}
                >
                  <Trash2 className="w-3.5 h-3.5" />
                </button>
              </div>
            ))
          )}
          <button
            type="button"
            onClick={() =>
              onExtraKvChange([...extraKv, { id: `kv-${Date.now()}-${Math.random()}`, key: '', value: '' }])
            }
            className="px-3 py-1.5 rounded-xl border text-xs font-medium inline-flex items-center gap-1 cursor-pointer"
            style={{ background: 'var(--surface)', borderColor: 'var(--border)', color: 'var(--text-2)' }}
          >
            <Plus className="w-3.5 h-3.5" />
            添加扩展参数
          </button>
        </div>
      </details>
    </div>
  );
}
