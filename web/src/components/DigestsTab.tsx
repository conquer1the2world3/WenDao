import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Activity,
  ExternalLink,
  KeyRound,
  LogOut,
  Pencil,
  Play,
  Plus,
  RefreshCw,
  Send,
} from 'lucide-react';
import { api, setStoredApiKey } from '../lib/api';
import {
  AI_STYLE_LABELS,
  CATEGORY_LIST,
  formatRelativeTime,
  getCategoryMeta,
} from '../lib/categories';
import { hapticLight, openExternalUrl } from '../lib/telegram';
import type { AiStyle, ContentCategory, DigestRule, NotificationMethod } from '../types/api';
import { BottomSheet } from './BottomSheet';
import { useTasks } from './TaskContext';
import { useToast } from './Toast';

interface DigestsTabProps {
  initialSubTab?: 'rules' | 'runs';
  onOpenItem: (itemId: string) => void;
  onLogout: () => void;
  authType: string;
}

export function DigestsTab({ initialSubTab = 'rules', onOpenItem, onLogout, authType }: DigestsTabProps) {
  const queryClient = useQueryClient();
  const { toast } = useToast();
  const { runningDigestRules, nowMs, triggerDigestRule } = useTasks();

  const [subTab, setSubTab] = useState<'rules' | 'runs'>(initialSubTab);
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);

  // Rule sheet state
  const [ruleSheetOpen, setRuleSheetOpen] = useState(false);
  const [editingRule, setEditingRule] = useState<DigestRule | null>(null);
  const [rName, setRName] = useState('');
  const [rCat, setRCat] = useState<ContentCategory>('news');
  const [rCron, setRCron] = useState('0 8 * * *');
  const [rMethod, setRMethod] = useState<NotificationMethod>('telegram');
  const [rStyle, setRStyle] = useState<AiStyle>('normal');
  const [rScore, setRScore] = useState('6.0');
  const [rMax, setRMax] = useState('15');
  const [rEnrich, setREnrich] = useState('6');
  const [rTopicDedup, setRTopicDedup] = useState(true);
  const [rEnableScoring, setREnableScoring] = useState(true);
  const [rRubric, setRRubric] = useState('');

  // Lingowhale credentials sheet
  const [lingoOpen, setLingoOpen] = useState(false);
  const [lwToken, setLwToken] = useState('');
  const [lwAuthToken, setLwAuthToken] = useState('');
  const [lwBId, setLwBId] = useState('');
  const [lwGuestId, setLwGuestId] = useState('');

  const rulesQuery = useQuery({
    queryKey: ['digest-rules'],
    queryFn: () => api.listDigestRules(),
  });

  const runsQuery = useQuery({
    queryKey: ['digest-runs'],
    queryFn: () => api.listDigestRuns({ page: 1, page_size: 20 }),
    enabled: subTab === 'runs',
  });

  const runDetailQuery = useQuery({
    queryKey: ['digest-run-detail', selectedRunId],
    queryFn: () => api.getDigestRunDetail(selectedRunId!),
    enabled: Boolean(selectedRunId),
  });

  const lingoQuery = useQuery({
    queryKey: ['lingowhale-status'],
    queryFn: () => api.getLingowhaleStatus(),
    retry: false,
  });

  const healthQuery = useQuery({
    queryKey: ['health'],
    queryFn: () => api.getHealth(),
  });

  const toggleRuleMutation = useMutation({
    mutationFn: (rule: DigestRule) => api.updateDigestRule(rule.id, { enabled: !rule.enabled }),
    onSuccess: (updated) => {
      queryClient.invalidateQueries({ queryKey: ['digest-rules'] });
      toast(`${updated.name} 已${updated.enabled ? '启用' : '暂停'}`);
    },
    onError: (e) => toast(e instanceof Error ? e.message : '切换失败', 'error'),
  });

  const saveRuleMutation = useMutation({
    mutationFn: () => {
      const payload = {
        name: rName.trim(),
        category: rCat,
        cron_expression: rCron.trim() || null,
        notification_method: rMethod,
        ai_style: rStyle,
        enable_scoring: rEnableScoring,
        score_threshold: rScore ? Number(rScore) : null,
        max_items: rMax ? Number(rMax) : null,
        topic_dedup: rTopicDedup,
        enable_enrichment: Number(rEnrich) > 0,
        enrich_top_n: Number(rEnrich) || 0,
        scoring_rubric: rRubric.trim() || null,
      };
      if (editingRule) {
        return api.updateDigestRule(editingRule.id, payload);
      }
      return api.createDigestRule({ ...payload, enabled: true });
    },
    onSuccess: (saved) => {
      queryClient.invalidateQueries({ queryKey: ['digest-rules'] });
      setRuleSheetOpen(false);
      toast(`已保存规则：${saved.name}`, 'success');
    },
    onError: (e) => toast(e instanceof Error ? e.message : '保存规则失败', 'error'),
  });

  const refreshLingoMutation = useMutation({
    mutationFn: () => api.refreshLingowhale(true),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['lingowhale-status'] });
      toast('语鲸 Token 续期成功 ✓', 'success');
    },
    onError: (e) => toast(e instanceof Error ? e.message : '续期失败', 'error'),
  });

  const updateLingoMutation = useMutation({
    mutationFn: () =>
      api.updateLingowhaleCredentials({
        token: lwToken.trim() || undefined,
        auth_token: lwAuthToken.trim() || undefined,
        b_id: lwBId.trim() || undefined,
        guest_id: lwGuestId.trim() || undefined,
        persist: true,
      }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['lingowhale-status'] });
      setLingoOpen(false);
      setLwToken('');
      setLwAuthToken('');
      setLwBId('');
      setLwGuestId('');
      toast('语鲸凭证已热更新并写入 .env ✓', 'success');
    },
    onError: (e) => toast(e instanceof Error ? e.message : '凭证更新失败', 'error'),
  });

  function openRuleForm(rule?: DigestRule) {
    if (rule) {
      setEditingRule(rule);
      setRName(rule.name);
      setRCat(rule.category);
      setRCron(rule.cron_expression || '');
      setRMethod(rule.notification_method);
      setRStyle(rule.ai_style);
      setRScore(rule.score_threshold !== null && rule.score_threshold !== undefined ? String(rule.score_threshold) : '');
      setRMax(rule.max_items !== null && rule.max_items !== undefined ? String(rule.max_items) : '');
      setREnrich(String(rule.enrich_top_n ?? 5));
      setRTopicDedup(rule.topic_dedup);
      setREnableScoring(rule.enable_scoring);
      setRRubric(rule.scoring_rubric || '');
    } else {
      setEditingRule(null);
      setRName('');
      setRCat('news');
      setRCron('0 8 * * *');
      setRMethod('telegram');
      setRStyle('normal');
      setRScore('6.0');
      setRMax('15');
      setREnrich('5');
      setRTopicDedup(true);
      setREnableScoring(true);
      setRRubric('');
    }
    setRuleSheetOpen(true);
  }

  const lingo = lingoQuery.data;
  const lingoAccess = lingo?.access_token;
  const lingoAuth = lingo?.auth_token;
  const lingoExpired = Boolean(lingoAccess?.expired || lingoAuth?.expired);
  const lingoDays = lingoAccess?.days_remaining;
  const health = healthQuery.data;

  return (
    <div className="px-3.5 sm:px-5 pt-3 pb-6 space-y-4">
      {/* 头部 + 分段切换 */}
      <div className="flex items-center justify-between gap-2">
        <div>
          <h2 className="font-editorial text-xl font-bold">推送与设置</h2>
          <p className="text-xs mt-0.5" style={{ color: 'var(--text-3)' }}>
            按分类独立推送规则 · 历史审计 · 运维
          </p>
        </div>

        <div
          className="flex rounded-xl p-1 border text-xs shrink-0"
          style={{ background: 'var(--surface-2)', borderColor: 'var(--border)' }}
        >
          <button
            type="button"
            onClick={() => setSubTab('rules')}
            className="px-2.5 py-1.5 rounded-lg font-medium cursor-pointer transition"
            style={{
              background: subTab === 'rules' ? 'var(--surface)' : 'transparent',
              color: subTab === 'rules' ? 'var(--accent)' : 'var(--text-2)',
            }}
          >
            推送规则
          </button>
          <button
            type="button"
            onClick={() => setSubTab('runs')}
            className="px-2.5 py-1.5 rounded-lg font-medium cursor-pointer transition"
            style={{
              background: subTab === 'runs' ? 'var(--surface)' : 'transparent',
              color: subTab === 'runs' ? 'var(--accent)' : 'var(--text-2)',
            }}
          >
            推送历史
          </button>
        </div>
      </div>

      {/* ==================== 子视图 A：分类推送规则 + 语鲸 + 健康 ==================== */}
      {subTab === 'rules' && (
        <div className="space-y-4">
          <div className="flex items-center justify-between">
            <span className="text-xs font-semibold uppercase tracking-wider" style={{ color: 'var(--text-3)' }}>
              分类推送规则 ({rulesQuery.data?.total ?? 0})
            </span>
            <button
              type="button"
              onClick={() => openRuleForm()}
              className="px-2.5 py-1.5 rounded-xl text-xs font-semibold flex items-center gap-1 cursor-pointer"
              style={{ background: 'var(--accent-soft)', color: 'var(--accent-text)' }}
            >
              <Plus className="w-3.5 h-3.5" />
              新建规则
            </button>
          </div>

          {rulesQuery.isLoading && (
            <div className="space-y-2.5">
              {[1, 2, 3].map((i) => (
                <div key={i} className="h-28 rounded-2xl skeleton" />
              ))}
            </div>
          )}

          <div className="space-y-2.5">
            {(rulesQuery.data?.items || []).map((rule) => {
              const cs = getCategoryMeta(rule.category);
              const startedAt = runningDigestRules[rule.id];
              const isTriggering = Boolean(startedAt);
              const elapsedSec = startedAt ? Math.max(0, Math.floor((nowMs - startedAt) / 1000)) : 0;
              return (
                <div
                  key={rule.id}
                  className="rounded-2xl p-3.5 border space-y-2.5"
                  style={{
                    background: 'var(--surface)',
                    borderColor: 'var(--border-soft)',
                    boxShadow: 'var(--shadow-card)',
                    opacity: rule.enabled ? 1 : 0.6,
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
                        <div className="text-sm font-semibold truncate">{rule.name}</div>
                        <div className="text-xs font-mono mt-0.5 truncate" style={{ color: 'var(--text-3)' }}>
                          {rule.cron_expression || '手动/直推'} · {AI_STYLE_LABELS[rule.ai_style] || rule.ai_style}
                          {rule.enable_scoring && rule.score_threshold ? ` · ≥${rule.score_threshold}分` : ''}
                        </div>
                      </div>
                    </div>

                    <button
                      type="button"
                      aria-label="启停规则"
                      onClick={() => {
                        hapticLight();
                        toggleRuleMutation.mutate(rule);
                      }}
                      className="w-11 h-6 rounded-full p-0.5 cursor-pointer shrink-0 flex items-center transition"
                      style={{
                        background: rule.enabled ? 'var(--accent)' : 'var(--border)',
                        justifyContent: rule.enabled ? 'flex-end' : 'flex-start',
                      }}
                    >
                      <span className="w-5 h-5 rounded-full bg-white shadow" />
                    </button>
                  </div>

                  <div
                    className="flex items-center justify-between gap-2 pt-2 border-t text-xs"
                    style={{ borderColor: 'var(--border-soft)' }}
                  >
                    <span className="truncate" style={{ color: 'var(--text-3)' }}>
                      {rule.last_run_at ? `上次 ${formatRelativeTime(rule.last_run_at)}` : '尚未执行'}
                      {rule.max_items ? ` · 上限${rule.max_items}条` : ''}
                    </span>

                    <div className="flex items-center gap-1.5 shrink-0">
                      <button
                        type="button"
                        onClick={() => openRuleForm(rule)}
                        className="px-2.5 py-1.5 rounded-lg border flex items-center gap-1 cursor-pointer"
                        style={{ borderColor: 'var(--border)', color: 'var(--text-2)' }}
                      >
                        <Pencil className="w-3 h-3" />
                        配置
                      </button>
                      <button
                        type="button"
                        disabled={isTriggering}
                        onClick={() => {
                          hapticLight();
                          triggerDigestRule(rule);
                        }}
                        className="px-2.5 py-1.5 rounded-lg font-medium flex items-center gap-1 cursor-pointer disabled:opacity-70 disabled:cursor-wait"
                        style={{ background: 'var(--accent-soft)', color: 'var(--accent-text)' }}
                      >
                        {isTriggering ? (
                          <RefreshCw className="w-3.5 h-3.5 animate-spin" />
                        ) : (
                          <Send className="w-3 h-3" />
                        )}
                        {isTriggering ? `推送中${elapsedSec > 0 ? ` ${elapsedSec}s` : '…'}` : '立即推送'}
                      </button>
                    </div>
                  </div>
                </div>
              );
            })}
          </div>

          {/* 语鲸自动续期与凭证卡片 */}
          <div
            className="rounded-2xl p-4 border space-y-3"
            style={{ background: 'var(--surface)', borderColor: 'var(--border)' }}
          >
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-2 text-sm font-semibold">
                <span>🐳</span>
                <span>语鲸 Token 续期状态</span>
              </div>
              <span
                className="text-xs px-2 py-0.5 rounded-md font-medium"
                style={{
                  background: lingoExpired
                    ? 'var(--err-bg)'
                    : lingo?.needs_warning
                      ? 'var(--warn-bg)'
                      : 'var(--ok-bg)',
                  color: lingoExpired
                    ? 'var(--err-text)'
                    : lingo?.needs_warning
                      ? 'var(--warn-text)'
                      : 'var(--ok-text)',
                }}
              >
                {lingoQuery.isLoading
                  ? '检测中…'
                  : lingoExpired
                    ? '已过期'
                    : typeof lingoDays === 'number'
                      ? `有效 · 剩 ${lingoDays} 天`
                      : lingoAccess?.configured
                        ? '已配置'
                        : '未配置'}
              </span>
            </div>

            <div className="text-xs space-y-0.5" style={{ color: 'var(--text-3)' }}>
              <div>
                b-id：{lingo?.b_id_configured ? '已配置' : '未配置'} · 自动续期：
                {lingo?.auto_refresh_enabled ? (lingo?.can_auto_refresh ? '就绪' : '缺参数') : '关闭'}
                {typeof lingoAuth?.days_remaining === 'number' ? ` · auth剩 ${lingoAuth.days_remaining} 天` : ''}
              </div>
              {lingo?.warning_message && (
                <div style={{ color: 'var(--warn-text)' }}>{lingo.warning_message}</div>
              )}
            </div>

            <div className="flex gap-2">
              <button
                type="button"
                disabled={refreshLingoMutation.isPending}
                onClick={() => refreshLingoMutation.mutate()}
                className="flex-1 py-2.5 rounded-xl text-xs font-medium border flex items-center justify-center gap-1 cursor-pointer disabled:opacity-50"
                style={{ background: 'var(--surface-2)', borderColor: 'var(--border)', color: 'var(--text)' }}
              >
                <RefreshCw className={`w-3.5 h-3.5 ${refreshLingoMutation.isPending ? 'animate-spin' : ''}`} />
                立即续期
              </button>
              <button
                type="button"
                onClick={() => setLingoOpen(true)}
                className="flex-1 py-2.5 rounded-xl text-xs font-medium border flex items-center justify-center gap-1 cursor-pointer"
                style={{ background: 'var(--surface)', borderColor: 'var(--border)', color: 'var(--accent)' }}
              >
                <KeyRound className="w-3.5 h-3.5" />
                更新凭证
              </button>
            </div>
          </div>

          {/* 系统健康与连接信息 */}
          <div
            className="rounded-2xl p-4 border space-y-2.5 text-xs"
            style={{ background: 'var(--surface)', borderColor: 'var(--border)' }}
          >
            <div className="flex items-center justify-between">
              <span className="font-semibold flex items-center gap-1.5 text-sm">
                <Activity className="w-4 h-4" style={{ color: 'var(--ok-text)' }} />
                系统状态 (v{health?.version || '2.0.0'})
              </span>
              <span
                className="px-2 py-0.5 rounded-md font-medium"
                style={{ background: 'var(--ok-bg)', color: 'var(--ok-text)' }}
              >
                {health?.status || 'online'}
              </span>
            </div>

            <div className="grid grid-cols-3 gap-2 pt-1">
              <div className="p-2 rounded-xl text-center" style={{ background: 'var(--surface-2)' }}>
                <div style={{ color: 'var(--text-3)' }}>PostgreSQL</div>
                <div className="font-semibold mt-0.5" style={{ color: health?.postgres_connected ? 'var(--ok-text)' : 'var(--err-text)' }}>
                  {health?.postgres_connected ? '已连接' : '异常'}
                </div>
              </div>
              <div className="p-2 rounded-xl text-center" style={{ background: 'var(--surface-2)' }}>
                <div style={{ color: 'var(--text-3)' }}>pgvector</div>
                <div className="font-semibold mt-0.5" style={{ color: health?.pgvector_enabled ? 'var(--ok-text)' : 'var(--warn-text)' }}>
                  {health?.pgvector_enabled ? '已启用' : '未启用'}
                </div>
              </div>
              <div className="p-2 rounded-xl text-center" style={{ background: 'var(--surface-2)' }}>
                <div style={{ color: 'var(--text-3)' }}>Redis</div>
                <div className="font-semibold mt-0.5" style={{ color: health?.redis_connected ? 'var(--ok-text)' : 'var(--err-text)' }}>
                  {health?.redis_connected ? '已连接' : '异常'}
                </div>
              </div>
            </div>

            <div
              className="pt-2 border-t flex items-center justify-between"
              style={{ borderColor: 'var(--border-soft)' }}
            >
              <span style={{ color: 'var(--text-3)' }}>
                当前会话：{authType === 'tma' ? 'Telegram Mini App 自动鉴权' : authType === 'api_key' ? '浏览器 API Key' : '本地开放模式'}
              </span>
              {authType === 'api_key' && (
                <button
                  type="button"
                  onClick={() => {
                    setStoredApiKey('');
                    onLogout();
                  }}
                  className="flex items-center gap-1 font-medium cursor-pointer"
                  style={{ color: 'var(--err-text)' }}
                >
                  <LogOut className="w-3.5 h-3.5" />
                  退出密钥
                </button>
              )}
            </div>
          </div>
        </div>
      )}

      {/* ==================== 子视图 B：推送历史 DigestRuns ==================== */}
      {subTab === 'runs' && (
        <div className="space-y-2.5">
          {runsQuery.isLoading && (
            <div className="space-y-2.5">
              {[1, 2, 3].map((i) => (
                <div key={i} className="h-28 rounded-2xl skeleton" />
              ))}
            </div>
          )}

          {!runsQuery.isLoading && (runsQuery.data?.items || []).length === 0 && (
            <div className="text-center py-12 text-xs" style={{ color: 'var(--text-3)' }}>
              暂无分类推送记录，可在「推送规则」中手动点一次立即推送
            </div>
          )}

          {(runsQuery.data?.items || []).map((run) => {
            const cs = getCategoryMeta(run.category);
            return (
              <article
                key={run.id}
                onClick={() => setSelectedRunId(run.id)}
                className="rounded-2xl p-3.5 border space-y-2 cursor-pointer"
                style={{
                  background: 'var(--surface)',
                  borderColor: 'var(--border-soft)',
                  boxShadow: 'var(--shadow-card)',
                }}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="text-sm font-semibold">
                    {cs.emoji} {cs.label}推送
                  </span>
                  <span className="text-xs" style={{ color: 'var(--text-3)' }}>
                    {formatRelativeTime(run.created_at)}
                  </span>
                </div>

                {run.ai_summary && (
                  <p className="text-xs leading-relaxed line-clamp-3" style={{ color: 'var(--text-2)' }}>
                    {run.ai_summary}
                  </p>
                )}

                <div
                  className="pt-2 border-t flex items-center justify-between text-xs"
                  style={{ borderColor: 'var(--border-soft)' }}
                >
                  <span style={{ color: 'var(--text-3)' }}>
                    入选 <strong style={{ color: 'var(--text)' }}>{run.item_ids.length}</strong> · 落选{' '}
                    {run.passed_item_ids.length}
                  </span>
                  {run.telegraph_url && (
                    <button
                      type="button"
                      onClick={(e) => {
                        e.stopPropagation();
                        openExternalUrl(run.telegraph_url!);
                      }}
                      className="flex items-center gap-1 font-medium cursor-pointer"
                      style={{ color: 'var(--accent)' }}
                    >
                      Telegraph
                      <ExternalLink className="w-3 h-3" />
                    </button>
                  )}
                </div>
              </article>
            );
          })}
        </div>
      )}

      {/* 编辑 / 新建规则 Bottom Sheet */}
      <BottomSheet
        open={ruleSheetOpen}
        onClose={() => setRuleSheetOpen(false)}
        title={editingRule ? `配置 · ${editingRule.name}` : '新建分类推送规则'}
      >
        <div className="space-y-3 text-xs">
          <div>
            <label className="block mb-1 font-medium" style={{ color: 'var(--text-2)' }}>
              规则名称
            </label>
            <input
              type="text"
              value={rName}
              onChange={(e) => setRName(e.target.value)}
              placeholder="例如：每日新闻早报"
              className="w-full px-3 py-2.5 rounded-xl border outline-none"
              style={{ background: 'var(--bg)', borderColor: 'var(--border)', color: 'var(--text)' }}
            />
          </div>

          <div className="grid grid-cols-2 gap-2.5">
            <div>
              <label className="block mb-1 font-medium" style={{ color: 'var(--text-2)' }}>
                推送分类
              </label>
              <select
                value={rCat}
                onChange={(e) => setRCat(e.target.value as ContentCategory)}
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
            <div>
              <label className="block mb-1 font-medium" style={{ color: 'var(--text-2)' }}>
                Cron 定时
              </label>
              <input
                type="text"
                value={rCron}
                onChange={(e) => setRCron(e.target.value)}
                placeholder="0 8 * * *"
                className="w-full px-3 py-2.5 rounded-xl border font-mono outline-none"
                style={{ background: 'var(--bg)', borderColor: 'var(--border)', color: 'var(--text)' }}
              />
            </div>
          </div>

          <div className="grid grid-cols-2 gap-2.5">
            <div>
              <label className="block mb-1 font-medium" style={{ color: 'var(--text-2)' }}>
                AI 摘要风格
              </label>
              <select
                value={rStyle}
                onChange={(e) => setRStyle(e.target.value as AiStyle)}
                className="w-full px-3 py-2.5 rounded-xl border"
                style={{ background: 'var(--bg)', borderColor: 'var(--border)', color: 'var(--text)' }}
              >
                <option value="concise">concise 简洁</option>
                <option value="normal">normal 标准</option>
                <option value="detailed">detailed 深度</option>
                <option value="humorous">humorous 幽默</option>
              </select>
            </div>
            <div>
              <label className="block mb-1 font-medium" style={{ color: 'var(--text-2)' }}>
                推送渠道
              </label>
              <select
                value={rMethod}
                onChange={(e) => setRMethod(e.target.value as NotificationMethod)}
                className="w-full px-3 py-2.5 rounded-xl border"
                style={{ background: 'var(--bg)', borderColor: 'var(--border)', color: 'var(--text)' }}
              >
                <option value="telegram">Telegram</option>
                <option value="webhook">Webhook</option>
                <option value="email">Email</option>
              </select>
            </div>
          </div>

          <div className="grid grid-cols-3 gap-2">
            <div>
              <label className="block mb-1 font-medium" style={{ color: 'var(--text-2)' }}>
                分数阈值
              </label>
              <input
                type="number"
                step="0.5"
                value={rScore}
                onChange={(e) => setRScore(e.target.value)}
                className="w-full px-2.5 py-2 rounded-xl border"
                style={{ background: 'var(--bg)', borderColor: 'var(--border)', color: 'var(--text)' }}
              />
            </div>
            <div>
              <label className="block mb-1 font-medium" style={{ color: 'var(--text-2)' }}>
                最大条数
              </label>
              <input
                type="number"
                value={rMax}
                onChange={(e) => setRMax(e.target.value)}
                className="w-full px-2.5 py-2 rounded-xl border"
                style={{ background: 'var(--bg)', borderColor: 'var(--border)', color: 'var(--text)' }}
              />
            </div>
            <div>
              <label className="block mb-1 font-medium" style={{ color: 'var(--text-2)' }}>
                富化 TopN
              </label>
              <input
                type="number"
                value={rEnrich}
                onChange={(e) => setREnrich(e.target.value)}
                className="w-full px-2.5 py-2 rounded-xl border"
                style={{ background: 'var(--bg)', borderColor: 'var(--border)', color: 'var(--text)' }}
              />
            </div>
          </div>

          <div className="flex items-center justify-between py-1">
            <label className="flex items-center gap-2 cursor-pointer">
              <input
                type="checkbox"
                checked={rEnableScoring}
                onChange={(e) => setREnableScoring(e.target.checked)}
              />
              <span>启用 AI 评分精选</span>
            </label>
            <label className="flex items-center gap-2 cursor-pointer">
              <input
                type="checkbox"
                checked={rTopicDedup}
                onChange={(e) => setRTopicDedup(e.target.checked)}
              />
              <span>跨源主题去重</span>
            </label>
          </div>

          <div>
            <label className="block mb-1 font-medium" style={{ color: 'var(--text-2)' }}>
              评分准则 (scoring_rubric)
            </label>
            <textarea
              rows={3}
              value={rRubric}
              onChange={(e) => setRRubric(e.target.value)}
              placeholder="可选：定制该分类的打分偏好…"
              className="w-full p-2.5 rounded-xl border outline-none"
              style={{ background: 'var(--bg)', borderColor: 'var(--border)', color: 'var(--text)' }}
            />
          </div>

          <button
            type="button"
            disabled={!rName.trim() || saveRuleMutation.isPending}
            onClick={() => saveRuleMutation.mutate()}
            className="w-full py-3 rounded-xl text-sm font-semibold cursor-pointer disabled:opacity-50"
            style={{ background: 'var(--accent)', color: '#ffffff' }}
          >
            {saveRuleMutation.isPending ? '保存中…' : '保存规则配置'}
          </button>
        </div>
      </BottomSheet>

      {/* 推送历史详情 Bottom Sheet */}
      <BottomSheet
        open={Boolean(selectedRunId)}
        onClose={() => setSelectedRunId(null)}
        title="推送批次详情"
      >
        {runDetailQuery.isLoading && <div className="h-32 rounded-2xl skeleton" />}
        {runDetailQuery.data && (
          <div className="space-y-4 text-xs">
            {runDetailQuery.data.ai_summary && (
              <div
                className="p-3.5 rounded-2xl border leading-relaxed whitespace-pre-wrap"
                style={{ background: 'var(--accent-soft)', borderColor: 'var(--border)', color: 'var(--text)' }}
              >
                {runDetailQuery.data.ai_summary}
              </div>
            )}

            <div className="space-y-2">
              <div className="font-semibold" style={{ color: 'var(--text-2)' }}>
                入选推送条目 ({runDetailQuery.data.items.length})
              </div>
              {runDetailQuery.data.items.map((it) => (
                <button
                  key={it.id}
                  type="button"
                  onClick={() => {
                    setSelectedRunId(null);
                    onOpenItem(it.id);
                  }}
                  className="w-full text-left p-3 rounded-xl border flex items-center justify-between gap-2 cursor-pointer"
                  style={{ background: 'var(--bg)', borderColor: 'var(--border-soft)' }}
                >
                  <span className="font-medium truncate">{it.title}</span>
                  <Play className="w-3 h-3 shrink-0" style={{ color: 'var(--accent)' }} />
                </button>
              ))}
            </div>

            {runDetailQuery.data.passed_items.length > 0 && (
              <div className="space-y-2">
                <div className="font-semibold" style={{ color: 'var(--text-3)' }}>
                  低分未入选条目 ({runDetailQuery.data.passed_items.length})
                </div>
                {runDetailQuery.data.passed_items.map((it) => (
                  <button
                    key={it.id}
                    type="button"
                    onClick={() => {
                      setSelectedRunId(null);
                      onOpenItem(it.id);
                    }}
                    className="w-full text-left p-2.5 rounded-xl border flex items-center justify-between gap-2 cursor-pointer opacity-75"
                    style={{ background: 'var(--bg)', borderColor: 'var(--border-soft)' }}
                  >
                    <span className="truncate">{it.title}</span>
                    {it.ai_score !== null && it.ai_score !== undefined && (
                      <span className="font-mono shrink-0" style={{ color: 'var(--text-3)' }}>
                        {it.ai_score.toFixed(1)}
                      </span>
                    )}
                  </button>
                ))}
              </div>
            )}
          </div>
        )}
      </BottomSheet>

      {/* 更新语鲸凭证 Bottom Sheet */}
      <BottomSheet
        open={lingoOpen}
        onClose={() => setLingoOpen(false)}
        title="🐳 更新语鲸初始凭证"
      >
        <div className="space-y-3 text-xs">
          <p style={{ color: 'var(--text-3)' }}>
            调用 <code className="font-mono">POST /api/v1/lingowhale/credentials</code>，热更新并持久化到{' '}
            <code className="font-mono">.env</code>，无需重启服务。至少填写一项：
          </p>
          <input
            type="password"
            value={lwToken}
            onChange={(e) => setLwToken(e.target.value)}
            placeholder="access-token (JWT)"
            className="w-full px-3 py-2.5 rounded-xl border font-mono outline-none"
            style={{ background: 'var(--bg)', borderColor: 'var(--border)', color: 'var(--text)' }}
          />
          <input
            type="password"
            value={lwAuthToken}
            onChange={(e) => setLwAuthToken(e.target.value)}
            placeholder="auth-token (JWT，留空默认与 access-token 相同)"
            className="w-full px-3 py-2.5 rounded-xl border font-mono outline-none"
            style={{ background: 'var(--bg)', borderColor: 'var(--border)', color: 'var(--text)' }}
          />
          <input
            type="text"
            value={lwBId}
            onChange={(e) => setLwBId(e.target.value)}
            placeholder="b-id (32位浏览器指纹)"
            className="w-full px-3 py-2.5 rounded-xl border font-mono outline-none"
            style={{ background: 'var(--bg)', borderColor: 'var(--border)', color: 'var(--text)' }}
          />
          <input
            type="text"
            value={lwGuestId}
            onChange={(e) => setLwGuestId(e.target.value)}
            placeholder="guest-id (可选)"
            className="w-full px-3 py-2.5 rounded-xl border font-mono outline-none"
            style={{ background: 'var(--bg)', borderColor: 'var(--border)', color: 'var(--text)' }}
          />
          <button
            type="button"
            disabled={
              updateLingoMutation.isPending ||
              (!lwToken.trim() && !lwAuthToken.trim() && !lwBId.trim() && !lwGuestId.trim())
            }
            onClick={() => updateLingoMutation.mutate()}
            className="w-full py-3 rounded-xl text-sm font-semibold cursor-pointer disabled:opacity-50"
            style={{ background: 'var(--accent)', color: '#ffffff' }}
          >
            {updateLingoMutation.isPending ? '更新中…' : '保存并热生效'}
          </button>
        </div>
      </BottomSheet>
    </div>
  );
}
