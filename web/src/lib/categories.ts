import type { ContentCategory } from '../types/api';

export interface CategoryMeta {
  key: ContentCategory;
  label: string;
  emoji: string;
  bgVar: string;
  barVar: string;
}

export const CATEGORY_LIST: CategoryMeta[] = [
  { key: 'news', label: '新闻', emoji: '📰', bgVar: 'var(--cat-news-bg)', barVar: 'var(--cat-news-bar)' },
  { key: 'article', label: '文章', emoji: '📄', bgVar: 'var(--cat-article-bg)', barVar: 'var(--cat-article-bar)' },
  { key: 'podcast', label: '播客', emoji: '🎧', bgVar: 'var(--cat-podcast-bg)', barVar: 'var(--cat-podcast-bar)' },
  { key: 'media', label: '多媒体', emoji: '🎬', bgVar: 'var(--cat-media-bg)', barVar: 'var(--cat-media-bar)' },
  { key: 'weather', label: '天气', emoji: '🌤️', bgVar: 'var(--cat-weather-bg)', barVar: 'var(--cat-weather-bar)' },
  { key: 'stock', label: '股票', emoji: '📈', bgVar: 'var(--cat-stock-bg)', barVar: 'var(--cat-stock-bar)' },
  { key: 'reminder', label: '提醒', emoji: '⏰', bgVar: 'var(--cat-reminder-bg)', barVar: 'var(--cat-reminder-bar)' },
  { key: 'custom', label: '自定义', emoji: '🛠️', bgVar: 'var(--cat-custom-bg)', barVar: 'var(--cat-custom-bar)' },
];

export const CATEGORY_MAP: Record<string, CategoryMeta> = Object.fromEntries(
  CATEGORY_LIST.map((c) => [c.key, c])
);

export function getCategoryMeta(cat: string): CategoryMeta {
  return CATEGORY_MAP[cat] || CATEGORY_MAP.custom;
}

export const AI_STYLE_LABELS: Record<string, string> = {
  concise: '简洁',
  normal: '标准',
  detailed: '深度',
  humorous: '幽默',
};

export function formatRelativeTime(iso?: string | null): string {
  if (!iso) return '';
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return '';
  const diffMs = Date.now() - date.getTime();
  if (diffMs < 0) {
    return `${date.getMonth() + 1}/${date.getDate()} ${String(date.getHours()).padStart(2, '0')}:${String(
      date.getMinutes()
    ).padStart(2, '0')}`;
  }
  const mins = Math.floor(diffMs / 60000);
  if (mins < 1) return '刚刚';
  if (mins < 60) return `${mins}分钟前`;
  const hours = Math.floor(mins / 60);
  if (hours < 24) return `${hours}小时前`;
  const days = Math.floor(hours / 24);
  if (days < 7) return `${days}天前`;
  return `${date.getMonth() + 1}/${date.getDate()}`;
}

export function formatDuration(seconds?: number): string {
  if (!seconds || seconds <= 0) return '';
  const h = Math.floor(seconds / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  const s = Math.floor(seconds % 60);
  if (h > 0) return `${h}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
  return `${m}:${String(s).padStart(2, '0')}`;
}
