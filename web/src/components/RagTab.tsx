import { useEffect, useRef, useState } from 'react';
import { useMutation, useQuery } from '@tanstack/react-query';
import { ArrowRight, Database, RefreshCw, Send, Sparkles } from 'lucide-react';
import { api } from '../lib/api';
import { CATEGORY_LIST, formatRelativeTime, getCategoryMeta } from '../lib/categories';
import type { ContentCategory, RagSourceItem } from '../types/api';
import { useTasks } from './TaskContext';

interface RagTabProps {
  pendingQuestion: string | null;
  onConsumePending: () => void;
  onOpenItem: (itemId: string) => void;
}

interface ChatMessage {
  id: string;
  role: 'user' | 'assistant';
  content: string;
  scope?: string;
  sources?: RagSourceItem[];
  tokensUsed?: number;
  error?: boolean;
}

const QUICK_PROMPTS = [
  '总结最近 3 天最重要的 AI 与科技动态',
  '近期文章和新闻里有哪些值得关注的工程实践？',
  '最近播客里讨论了哪些核心话题？',
];

export function RagTab({ pendingQuestion, onConsumePending, onOpenItem }: RagTabProps) {
  const { runningRagBackfill, nowMs, triggerRagBackfill } = useTasks();
  const [category, setCategory] = useState<ContentCategory | ''>('');
  const [days, setDays] = useState<number>(14);
  const [input, setInput] = useState('');
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const scrollEndRef = useRef<HTMLDivElement | null>(null);

  const statsQuery = useQuery({
    queryKey: ['rag-stats'],
    queryFn: () => api.ragStats(),
  });

  const isBackfilling = runningRagBackfill !== null;
  const backfillSec = runningRagBackfill
    ? Math.max(0, Math.floor((nowMs - runningRagBackfill) / 1000))
    : 0;

  const queryMutation = useMutation({
    mutationFn: (q: string) =>
      api.ragQuery({
        query: q,
        category: category || null,
        days,
        top_k: 6,
      }),
    onSuccess: (res) => {
      setMessages((prev) => [
        ...prev,
        {
          id: `a-${Date.now()}`,
          role: 'assistant',
          content: res.answer,
          sources: res.sources,
          tokensUsed: res.tokens_used,
        },
      ]);
    },
    onError: (e) => {
      setMessages((prev) => [
        ...prev,
        {
          id: `e-${Date.now()}`,
          role: 'assistant',
          content: e instanceof Error ? e.message : 'RAG 检索失败，请稍后重试',
          error: true,
        },
      ]);
    },
  });

  function sendQuestion(text?: string) {
    const q = (text ?? input).trim();
    if (!q || queryMutation.isPending) return;
    setInput('');
    const catLabel = category ? getCategoryMeta(category).label : '全部分类';
    setMessages((prev) => [
      ...prev,
      {
        id: `u-${Date.now()}`,
        role: 'user',
        content: q,
        scope: `${catLabel} · 近 ${days} 天`,
      },
    ]);
    queryMutation.mutate(q);
  }

  useEffect(() => {
    if (pendingQuestion) {
      const q = pendingQuestion;
      onConsumePending();
      sendQuestion(q);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pendingQuestion]);

  useEffect(() => {
    scrollEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages, queryMutation.isPending]);

  const stats = statsQuery.data;
  const unindexed = stats ? Math.max(0, stats.total_items - stats.indexed_items) : 0;

  return (
    <div className="flex flex-col h-[calc(100dvh-56px-70px)] lg:h-[calc(100dvh-24px)]">
      {/* 顶部向量库状态与范围选择 */}
      <div
        className="px-3.5 sm:px-5 py-2.5 border-b space-y-2 shrink-0"
        style={{ background: 'var(--surface-2)', borderColor: 'var(--border-soft)' }}
      >
        <div className="flex items-center justify-between gap-2 text-xs">
          <div className="flex items-center gap-1.5 min-w-0">
            <Database className="w-3.5 h-3.5 shrink-0" style={{ color: 'var(--ok-text)' }} />
            <span className="truncate" style={{ color: 'var(--text-2)' }}>
              pgvector 已索引{' '}
              <strong style={{ color: 'var(--text)' }}>
                {stats ? `${stats.indexed_items} / ${stats.total_items}` : '…'}
              </strong>
            </span>
          </div>
          <button
            type="button"
            disabled={isBackfilling}
            onClick={() => triggerRagBackfill(100)}
            className="px-2.5 py-1 rounded-lg border text-xs font-medium flex items-center gap-1 cursor-pointer shrink-0 disabled:opacity-70 disabled:cursor-wait"
            style={{ background: 'var(--surface)', borderColor: 'var(--border)', color: 'var(--text-2)' }}
          >
            <RefreshCw className={`w-3 h-3 ${isBackfilling ? 'animate-spin' : ''}`} />
            {isBackfilling
              ? `补全中${backfillSec > 0 ? ` ${backfillSec}s` : '…'}`
              : unindexed > 0
                ? `补全 (${unindexed})`
                : '补全索引'}
          </button>
        </div>

        <div className="flex items-center gap-2 text-xs">
          <select
            value={category}
            onChange={(e) => setCategory(e.target.value as ContentCategory | '')}
            className="px-2.5 py-1.5 rounded-xl border text-xs"
            style={{ background: 'var(--surface)', borderColor: 'var(--border)', color: 'var(--text)' }}
          >
            <option value="">全部分类</option>
            {CATEGORY_LIST.map((c) => (
              <option key={c.key} value={c.key}>
                {c.emoji} 仅{c.label}
              </option>
            ))}
          </select>

          <select
            value={days}
            onChange={(e) => setDays(Number(e.target.value))}
            className="px-2.5 py-1.5 rounded-xl border text-xs"
            style={{ background: 'var(--surface)', borderColor: 'var(--border)', color: 'var(--text)' }}
          >
            <option value={7}>近 7 天</option>
            <option value={14}>近 14 天</option>
            <option value={30}>近 30 天</option>
            <option value={90}>近 90 天</option>
            <option value={365}>近 1 年</option>
          </select>
        </div>
      </div>

      {/* 对话消息流 */}
      <div className="flex-1 overflow-y-auto px-3.5 sm:px-5 py-4 space-y-3.5">
        {messages.length === 0 && (
          <div
            className="rounded-2xl p-4 border space-y-3"
            style={{ background: 'var(--surface)', borderColor: 'var(--border)' }}
          >
            <div className="flex items-center gap-1.5 text-sm font-semibold">
              <Sparkles className="w-4 h-4" style={{ color: 'var(--accent)' }} />
              向你的历史订阅知识库提问
            </div>
            <p className="text-xs leading-relaxed" style={{ color: 'var(--text-2)' }}>
              基于 PostgreSQL <code className="font-mono">pgvector</code> +{' '}
              <code className="font-mono">pg_trgm</code> 混合检索，跨新闻、深度文章与播客转写全文作答，并附带可跳转原文的引用来源。
            </p>
            <div className="flex flex-wrap gap-2 pt-1">
              {QUICK_PROMPTS.map((p) => (
                <button
                  key={p}
                  type="button"
                  onClick={() => sendQuestion(p)}
                  className="text-xs px-3 py-2 rounded-xl border text-left cursor-pointer transition"
                  style={{
                    background: 'var(--surface-2)',
                    borderColor: 'var(--border)',
                    color: 'var(--text)',
                  }}
                >
                  {p}
                </button>
              ))}
            </div>
          </div>
        )}

        {messages.map((msg) =>
          msg.role === 'user' ? (
            <div key={msg.id} className="flex justify-end">
              <div
                className="max-w-[85%] rounded-2xl rounded-br-md px-3.5 py-2.5 text-sm leading-relaxed"
                style={{ background: 'var(--accent)', color: '#ffffff' }}
              >
                <div className="whitespace-pre-wrap">{msg.content}</div>
                {msg.scope && <div className="text-[11px] opacity-80 mt-1">范围：{msg.scope}</div>}
              </div>
            </div>
          ) : (
            <div
              key={msg.id}
              className="rounded-2xl rounded-bl-md p-4 border space-y-3"
              style={{
                background: msg.error ? 'var(--err-bg)' : 'var(--surface)',
                borderColor: 'var(--border)',
                color: msg.error ? 'var(--err-text)' : 'var(--text)',
              }}
            >
              <div className="text-sm leading-relaxed whitespace-pre-wrap">{msg.content}</div>

              {msg.sources && msg.sources.length > 0 && (
                <div
                  className="pt-2.5 border-t space-y-1.5"
                  style={{ borderColor: 'var(--border-soft)' }}
                >
                  <div className="flex items-center justify-between text-xs" style={{ color: 'var(--text-3)' }}>
                    <span>引用来源（点击查看详情）</span>
                    {msg.tokensUsed ? <span className="font-mono">{msg.tokensUsed} tokens</span> : null}
                  </div>
                  {msg.sources.map((src) => {
                    const cs = getCategoryMeta(src.category);
                    return (
                      <button
                        key={src.item_id}
                        type="button"
                        onClick={() => onOpenItem(src.item_id)}
                        className="w-full text-left px-3 py-2 rounded-xl border flex items-center justify-between gap-2 cursor-pointer"
                        style={{ background: 'var(--surface-2)', borderColor: 'var(--border-soft)' }}
                      >
                        <div className="min-w-0">
                          <div className="text-xs font-medium truncate" style={{ color: 'var(--text)' }}>
                            {cs.emoji} {src.title}
                          </div>
                          <div className="text-[11px] mt-0.5 truncate" style={{ color: 'var(--text-3)' }}>
                            {src.source_names.join(' · ')}
                            {src.published_at ? ` · ${formatRelativeTime(src.published_at)}` : ''}
                          </div>
                        </div>
                        <div className="flex items-center gap-1 shrink-0">
                          <span className="text-xs font-mono font-semibold" style={{ color: 'var(--accent)' }}>
                            {(src.similarity * 100).toFixed(0)}%
                          </span>
                          <ArrowRight className="w-3.5 h-3.5" style={{ color: 'var(--text-3)' }} />
                        </div>
                      </button>
                    );
                  })}
                </div>
              )}
            </div>
          )
        )}

        {queryMutation.isPending && (
          <div
            className="rounded-2xl rounded-bl-md p-4 border space-y-2"
            style={{ background: 'var(--surface)', borderColor: 'var(--border)' }}
          >
            <div className="flex items-center gap-2 text-xs" style={{ color: 'var(--accent)' }}>
              <RefreshCw className="w-3.5 h-3.5 animate-spin" />
              正在混合检索并生成回答…
            </div>
            <div className="h-3.5 w-3/4 rounded skeleton" />
            <div className="h-3.5 w-1/2 rounded skeleton" />
          </div>
        )}

        <div ref={scrollEndRef} />
      </div>

      {/* 吸底输入栏 */}
      <div
        className="px-3.5 sm:px-5 py-2.5 border-t flex items-center gap-2 shrink-0"
        style={{ background: 'var(--surface)', borderColor: 'var(--border-soft)' }}
      >
        <input
          type="text"
          value={input}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.shiftKey) {
              e.preventDefault();
              sendQuestion();
            }
          }}
          placeholder="基于已入池内容提问…"
          className="flex-1 px-3.5 py-2.5 rounded-xl border outline-none"
          style={{ background: 'var(--bg)', borderColor: 'var(--border)', color: 'var(--text)' }}
        />
        <button
          type="button"
          disabled={!input.trim() || queryMutation.isPending}
          onClick={() => sendQuestion()}
          className="min-h-[44px] px-4 rounded-xl text-xs font-semibold flex items-center gap-1 cursor-pointer shrink-0 disabled:opacity-50"
          style={{ background: 'var(--accent)', color: '#ffffff' }}
        >
          <Send className="w-3.5 h-3.5" />
          提问
        </button>
      </div>
    </div>
  );
}
