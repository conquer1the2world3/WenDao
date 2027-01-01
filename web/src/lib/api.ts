import { getTelegramInitData } from './telegram';
import type {
  AsyncTaskInfo,
  AsyncTasksListResponse,
  AuthMeResponse,
  ContentCategory,
  DigestRule,
  DigestRulesListResponse,
  DigestRunDetail,
  DigestRunsPageResponse,
  FeedItem,
  FeedItemDetail,
  HealthV2Response,
  ItemsPageResponse,
  ItemsStats,
  LingowhaleStatusResponse,
  RagQueryRequest,
  RagQueryResponse,
  RagStatsResponse,
  Source,
  SourcePreset,
  SourcesListResponse,
} from '../types/api';

const API_KEY_STORAGE = 'wendao_api_key';

export function getStoredApiKey(): string {
  try {
    return localStorage.getItem(API_KEY_STORAGE) || '';
  } catch {
    return '';
  }
}

export function setStoredApiKey(key: string): void {
  try {
    if (key.trim()) {
      localStorage.setItem(API_KEY_STORAGE, key.trim());
    } else {
      localStorage.removeItem(API_KEY_STORAGE);
    }
  } catch {
    // ignore storage quota errors
  }
}

export class ApiError extends Error {
  status: number;
  code: string;
  fields: Record<string, unknown>;

  constructor(status: number, code: string, detail: string, fields: Record<string, unknown> = {}) {
    super(detail);
    this.status = status;
    this.code = code;
    this.fields = fields;
  }
}

async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
    ...(options.headers as Record<string, string> | undefined),
  };

  const initData = getTelegramInitData();
  if (initData) {
    headers['X-Telegram-Init-Data'] = initData;
  }

  const apiKey = getStoredApiKey();
  if (apiKey && !headers['X-API-Key']) {
    headers['X-API-Key'] = apiKey;
  }

  const res = await fetch(path, {
    ...options,
    headers,
  });

  if (!res.ok) {
    let code = `HTTP_${res.status}`;
    let detail = res.statusText || `HTTP ${res.status}`;
    let fields: Record<string, unknown> = {};
    try {
      const body = await res.json();
      if (typeof body?.code === 'string') code = body.code;
      if (typeof body?.detail === 'string') detail = body.detail;
      else if (body?.detail?.detail) detail = body.detail.detail;
      if (body?.fields && typeof body.fields === 'object') fields = body.fields;
    } catch {
      // ignore non-JSON error
    }
    throw new ApiError(res.status, code, detail, fields);
  }

  if (res.status === 204) {
    return undefined as T;
  }
  return (await res.json()) as T;
}

export interface ListItemsParams {
  category?: ContentCategory | null;
  source_id?: string | null;
  status?: string | null;
  is_read?: boolean | null;
  is_starred?: boolean | null;
  min_score?: number | null;
  tag?: string | null;
  q?: string | null;
  sort?: 'published_desc' | 'fetched_desc' | 'score_desc';
  page?: number;
  page_size?: number;
}

export const api = {
  // Auth & Health
  getAuthMe: (overrideApiKey?: string) =>
    request<AuthMeResponse>('/api/v1/auth/me', {
      headers: overrideApiKey ? { 'X-API-Key': overrideApiKey } : undefined,
    }),

  getHealth: () => request<HealthV2Response>('/api/v1/health/'),

  // Items
  getItemsStats: () => request<ItemsStats>('/api/v1/items/stats'),

  listItems: (params: ListItemsParams = {}) => {
    const qs = new URLSearchParams();
    if (params.category) qs.set('category', params.category);
    if (params.source_id) qs.set('source_id', params.source_id);
    if (params.status) qs.set('status', params.status);
    if (params.is_read !== undefined && params.is_read !== null) qs.set('is_read', String(params.is_read));
    if (params.is_starred !== undefined && params.is_starred !== null) qs.set('is_starred', String(params.is_starred));
    if (params.min_score !== undefined && params.min_score !== null) qs.set('min_score', String(params.min_score));
    if (params.tag) qs.set('tag', params.tag);
    if (params.q && params.q.trim()) qs.set('q', params.q.trim());
    if (params.sort) qs.set('sort', params.sort);
    if (params.page) qs.set('page', String(params.page));
    if (params.page_size) qs.set('page_size', String(params.page_size));
    const qStr = qs.toString();
    return request<ItemsPageResponse>(`/api/v1/items${qStr ? `?${qStr}` : ''}`);
  },

  getItemDetail: (itemId: string) => request<FeedItemDetail>(`/api/v1/items/${itemId}`),

  patchItem: (itemId: string, body: { is_read?: boolean; is_starred?: boolean; status?: string }) =>
    request<FeedItem>(`/api/v1/items/${itemId}`, {
      method: 'PATCH',
      body: JSON.stringify(body),
    }),

  batchMarkRead: (body: {
    item_ids?: string[];
    category?: ContentCategory;
    before?: string;
    is_read?: boolean;
  }) =>
    request<{ updated: number }>('/api/v1/items/batch-read', {
      method: 'POST',
      body: JSON.stringify({ is_read: true, ...body }),
    }),

  // Sources
  listSources: (params?: { category?: string; provider?: string; enabled?: boolean }) => {
    const qs = new URLSearchParams();
    if (params?.category) qs.set('category', params.category);
    if (params?.provider) qs.set('provider', params.provider);
    if (params?.enabled !== undefined) qs.set('enabled', String(params.enabled));
    const qStr = qs.toString();
    return request<SourcesListResponse>(`/api/v1/sources${qStr ? `?${qStr}` : ''}`);
  },

  createSource: (body: {
    name: string;
    provider: string;
    category?: string;
    fetch_config: Record<string, unknown>;
    fetch_cron?: string | null;
    enabled?: boolean;
  }) =>
    request<Source>('/api/v1/sources', {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  updateSource: (
    sourceId: string,
    body: Partial<{
      name: string;
      provider: string;
      category: string;
      fetch_config: Record<string, unknown>;
      fetch_cron: string | null;
      enabled: boolean;
    }>
  ) =>
    request<Source>(`/api/v1/sources/${sourceId}`, {
      method: 'PUT',
      body: JSON.stringify(body),
    }),

  deleteSource: (sourceId: string, deleteItems = false) =>
    request<{ deleted: boolean; id: string; deleted_items: number }>(
      `/api/v1/sources/${sourceId}?delete_items=${deleteItems}`,
      { method: 'DELETE' }
    ),

  fetchSourceNow: (sourceId: string) =>
    request<AsyncTaskInfo>(`/api/v1/sources/${sourceId}/fetch?async_mode=true`, {
      method: 'POST',
    }),

  getSourcePresets: (params?: { q?: string; category?: string }) => {
    const qs = new URLSearchParams();
    if (params?.q) qs.set('q', params.q);
    if (params?.category) qs.set('category', params.category);
    const qStr = qs.toString();
    return request<{ total: number; items: SourcePreset[] }>(
      `/api/v1/sources/presets${qStr ? `?${qStr}` : ''}`
    );
  },

  createSourceFromPreset: (body: {
    preset_id: string;
    name?: string;
    category?: string;
    fetch_cron?: string | null;
    fetch_config_overrides?: Record<string, unknown>;
  }) =>
    request<Source>('/api/v1/sources/from-preset', {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  // Digests (Rules & Runs)
  listDigestRules: () => request<DigestRulesListResponse>('/api/v1/digests/rules'),

  createDigestRule: (body: Partial<DigestRule> & { name: string; category: ContentCategory }) =>
    request<DigestRule>('/api/v1/digests/rules', {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  updateDigestRule: (ruleId: string, body: Partial<DigestRule>) =>
    request<DigestRule>(`/api/v1/digests/rules/${ruleId}`, {
      method: 'PUT',
      body: JSON.stringify(body),
    }),

  deleteDigestRule: (ruleId: string) =>
    request<{ deleted: boolean; id: string }>(`/api/v1/digests/rules/${ruleId}`, {
      method: 'DELETE',
    }),

  triggerDigestRule: (ruleId: string, fetchFirst = true) =>
    request<AsyncTaskInfo>(`/api/v1/digests/rules/${ruleId}/trigger`, {
      method: 'POST',
      body: JSON.stringify({ fetch_first: fetchFirst, async_mode: true }),
    }),

  listDigestRuns: (params?: { category?: string; page?: number; page_size?: number }) => {
    const qs = new URLSearchParams();
    if (params?.category) qs.set('category', params.category);
    if (params?.page) qs.set('page', String(params.page));
    if (params?.page_size) qs.set('page_size', String(params.page_size));
    const qStr = qs.toString();
    return request<DigestRunsPageResponse>(`/api/v1/digests/runs${qStr ? `?${qStr}` : ''}`);
  },

  getDigestRunDetail: (runId: string) => request<DigestRunDetail>(`/api/v1/digests/runs/${runId}`),

  // RAG v2
  ragQuery: (body: RagQueryRequest) =>
    request<RagQueryResponse>('/api/v1/rag/query', {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  ragStats: () => request<RagStatsResponse>('/api/v1/rag/stats'),

  ragBackfill: (limit = 100) =>
    request<AsyncTaskInfo>(`/api/v1/rag/backfill?limit=${limit}&async_mode=true`, {
      method: 'POST',
    }),

  // Async background tasks
  listTasks: (params?: { status?: string; kind?: string; ids?: string[]; limit?: number }) => {
    const qs = new URLSearchParams();
    if (params?.status) qs.set('status', params.status);
    if (params?.kind) qs.set('kind', params.kind);
    if (params?.ids && params.ids.length > 0) qs.set('ids', params.ids.join(','));
    if (params?.limit) qs.set('limit', String(params.limit));
    const qStr = qs.toString();
    return request<AsyncTasksListResponse>(`/api/v1/tasks${qStr ? `?${qStr}` : ''}`);
  },

  getTask: (taskId: string) => request<AsyncTaskInfo>(`/api/v1/tasks/${taskId}`),

  // Lingowhale
  getLingowhaleStatus: () => request<LingowhaleStatusResponse>('/api/v1/lingowhale/status'),

  refreshLingowhale: (force = false) =>
    request<Record<string, unknown>>('/api/v1/lingowhale/refresh', {
      method: 'POST',
      body: JSON.stringify({ persist: true, force }),
    }),

  updateLingowhaleCredentials: (body: {
    token?: string;
    auth_token?: string;
    b_id?: string;
    guest_id?: string;
    persist?: boolean;
  }) =>
    request<Record<string, unknown>>('/api/v1/lingowhale/credentials', {
      method: 'POST',
      body: JSON.stringify({ persist: true, ...body }),
    }),
};
