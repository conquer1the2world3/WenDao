/**
 * WenDao v2.0 TypeScript data contracts strictly matching docs/API_V2_SPEC.md & app/schemas/v2.py
 */

export type ContentCategory =
  | 'news'
  | 'article'
  | 'podcast'
  | 'media'
  | 'weather'
  | 'stock'
  | 'reminder'
  | 'custom';

export type ProviderType =
  | 'folo'
  | 'lingowhale'
  | 'zhihu'
  | 'rss'
  | 'weather'
  | 'stock'
  | 'reminder'
  | 'custom';

export type ItemStatus = 'new' | 'pushed' | 'passed' | 'archived';
export type NotificationMethod = 'telegram' | 'webhook' | 'email';
export type AiStyle = 'concise' | 'normal' | 'detailed' | 'humorous';

export interface ApiErrorPayload {
  code: string;
  detail: string;
  fields?: Record<string, unknown>;
}

export interface AuthMeResponse {
  authenticated: boolean;
  auth_type: 'tma' | 'api_key' | 'open' | 'none';
  requires_auth: boolean;
  user?: {
    id: number;
    username?: string | null;
    first_name?: string | null;
    last_name?: string | null;
  } | null;
}

export interface SourceRef {
  source_id?: string | null;
  name: string;
  provider: string;
}

export interface AudioMeta {
  audio_url?: string;
  duration_sec?: number;
  transcription?: string;
  full_translation?: string;
  vocabulary?: Array<{ term: string; meaning: string }>;
  [key: string]: unknown;
}

export interface EnrichedBlock {
  id?: string;
  title: string;
  content: string;
  refs?: Array<{
    item_id?: string;
    date?: string;
    source?: string;
    title?: string;
  }>;
}

export interface FeedItem {
  id: string;
  category: ContentCategory;
  title: string;
  summary: string;
  url: string;
  fallback_url?: string | null;
  author?: string | null;
  cover_image?: string | null;
  sources: SourceRef[];
  merged_count: number;
  ai_score?: number | null;
  ai_reason?: string | null;
  ai_tags: string[];
  status: ItemStatus;
  is_read: boolean;
  is_starred: boolean;
  has_full_content: boolean;
  audio_meta?: AudioMeta | null;
  published_at?: string | null;
  fetched_at: string;
}

export interface FeedItemDetail extends FeedItem {
  content: string;
  content_html?: string | null;
  images: string[];
  viewpoints: string[];
  enriched_blocks: EnrichedBlock[];
}

export interface ItemsPageResponse {
  total: number;
  page: number;
  page_size: number;
  items: FeedItem[];
}

export interface CategoryStats {
  total: number;
  unread: number;
  today: number;
}

export interface ItemsStats {
  today_pushed: number;
  active_sources: number;
  unread_total: number;
  read_total: number;
  starred_total: number;
  by_category: Record<string, CategoryStats>;
}

export interface Source {
  id: string;
  name: string;
  provider: ProviderType;
  category: ContentCategory;
  fetch_config: Record<string, unknown>;
  fetch_cron?: string | null;
  enabled: boolean;
  last_fetched_at?: string | null;
  last_status?: string | null;
  last_error?: string | null;
  last_fetched_count: number;
  created_at: string;
}

export interface SourcesListResponse {
  total: number;
  items: Source[];
}

export interface SourceFetchResponse {
  source_id: string;
  fetched: number;
  inserted: number;
  merged_duplicates: number;
  duration_ms: number;
}

export interface SourcePreset {
  id: string;
  name: string;
  category: ContentCategory;
  provider: ProviderType;
  description: string;
  tags: string[];
  fetch_config: Record<string, unknown>;
  fetch_cron?: string | null;
}

export interface DigestRule {
  id: string;
  name: string;
  category: ContentCategory;
  cron_expression?: string | null;
  notification_method: NotificationMethod;
  webhook_url?: string | null;
  ai_style: AiStyle;
  profile?: string | null;
  enable_scoring: boolean;
  score_threshold?: number | null;
  max_items?: number | null;
  default_source_limit?: number | null;
  topic_dedup: boolean;
  enable_enrichment: boolean;
  enrich_top_n: number;
  scoring_rubric?: string | null;
  enabled: boolean;
  last_run_at?: string | null;
}

export interface DigestRulesListResponse {
  total: number;
  items: DigestRule[];
}

export interface DigestRun {
  id: string;
  rule_id?: string | null;
  category: ContentCategory;
  ai_summary: string;
  telegraph_url?: string | null;
  item_ids: string[];
  passed_item_ids: string[];
  source_stats: Record<string, unknown>;
  created_at: string;
}

export interface DigestRunDetail extends DigestRun {
  items: FeedItem[];
  passed_items: FeedItem[];
}

export interface DigestRunsPageResponse {
  total: number;
  page: number;
  page_size: number;
  items: DigestRun[];
}

export interface RagQueryRequest {
  query: string;
  category?: ContentCategory | null;
  days?: number;
  top_k?: number;
}

export interface RagSourceItem {
  item_id: string;
  category: ContentCategory;
  title: string;
  url: string;
  source_names: string[];
  published_at?: string | null;
  similarity: number;
}

export interface RagQueryResponse {
  answer: string;
  tokens_used: number;
  sources: RagSourceItem[];
}

export interface RagStatsResponse {
  total_items: number;
  indexed_items: number;
  embedding_model: string;
  embedding_dim: number;
}

export interface AsyncTaskInfo {
  task_id: string;
  kind: 'digest_trigger' | 'source_fetch' | 'rag_backfill' | string;
  target_id?: string | null;
  target_name: string;
  status: 'running' | 'succeeded' | 'failed';
  created_at: string;
  started_at: string;
  finished_at?: string | null;
  result?: Record<string, unknown> | null;
  error?: string | null;
}

export interface AsyncTasksListResponse {
  total: number;
  items: AsyncTaskInfo[];
}

export interface HealthV2Response {
  status: string;
  version: string;
  timestamp: string;
  redis_connected: boolean;
  postgres_connected: boolean;
  pgvector_enabled: boolean;
  queue_status: Record<string, number>;
  uptime: number;
}

export interface LingowhaleTokenInfo {
  configured: boolean;
  expired: boolean;
  expires_at: string | null;
  days_remaining: number | null;
}

export interface LingowhaleStatusResponse {
  success: boolean;
  b_id_configured: boolean;
  user_id_configured: boolean;
  refresh_threshold_days: number;
  access_token?: LingowhaleTokenInfo;
  auth_token?: LingowhaleTokenInfo;
  auto_refresh_enabled?: boolean;
  can_auto_refresh?: boolean;
  needs_warning?: boolean;
  warning_message?: string;
}
