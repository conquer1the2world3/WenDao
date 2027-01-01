import React, { createContext, useCallback, useContext, useEffect, useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { api } from '../lib/api';
import type { AsyncTaskInfo, DigestRule, Source } from '../types/api';
import { useToast } from './Toast';

interface TaskContextValue {
  /** ruleId -> startedAt timestamp (ms) */
  runningDigestRules: Record<string, number>;
  /** sourceId -> startedAt timestamp (ms) */
  runningSourceFetches: Record<string, number>;
  /** startedAt timestamp (ms) if RAG backfill is running */
  runningRagBackfill: number | null;
  /** Current tick timestamp (ms), updates every 1s only while any task is running */
  nowMs: number;
  triggerDigestRule: (rule: DigestRule) => void;
  fetchSourceNow: (source: Source) => void;
  triggerRagBackfill: (limit?: number) => void;
}

const TaskContext = createContext<TaskContextValue>({
  runningDigestRules: {},
  runningSourceFetches: {},
  runningRagBackfill: null,
  nowMs: Date.now(),
  triggerDigestRule: () => {},
  fetchSourceNow: () => {},
  triggerRagBackfill: () => {},
});

export function useTasks() {
  return useContext(TaskContext);
}

function parseStartMs(iso?: string): number {
  if (!iso) return Date.now();
  const parsed = Date.parse(iso);
  return Number.isNaN(parsed) ? Date.now() : parsed;
}

export function TaskProvider({
  enabled,
  children,
}: {
  enabled: boolean;
  children: React.ReactNode;
}) {
  const queryClient = useQueryClient();
  const { toast } = useToast();

  /** taskId -> AsyncTaskInfo for all currently tracked running tasks */
  const trackedRef = useRef<Map<string, AsyncTaskInfo>>(new Map());
  /** Prevent duplicate toast for the same finished task_id */
  const notifiedRef = useRef<Set<string>>(new Set());
  /** Prevent double-click while POST /trigger is in flight */
  const submittingRef = useRef<Set<string>>(new Set());

  const [runningDigestRules, setRunningDigestRules] = useState<Record<string, number>>({});
  const [runningSourceFetches, setRunningSourceFetches] = useState<Record<string, number>>({});
  const [runningRagBackfill, setRunningRagBackfill] = useState<number | null>(null);
  const [nowMs, setNowMs] = useState<number>(() => Date.now());

  const syncUiFromTracked = useCallback(() => {
    const digests: Record<string, number> = {};
    const sources: Record<string, number> = {};
    let ragStart: number | null = null;

    for (const task of trackedRef.current.values()) {
      if (task.status !== 'running') continue;
      const startMs = parseStartMs(task.started_at || task.created_at);
      if (task.kind === 'digest_trigger' && task.target_id) {
        digests[task.target_id] = startMs;
      } else if (task.kind === 'source_fetch' && task.target_id) {
        sources[task.target_id] = startMs;
      } else if (task.kind === 'rag_backfill') {
        ragStart = startMs;
      }
    }

    setRunningDigestRules(digests);
    setRunningSourceFetches(sources);
    setRunningRagBackfill(ragStart);
  }, []);

  const handleFinishedTask = useCallback(
    (task: AsyncTaskInfo) => {
      trackedRef.current.delete(task.task_id);
      if (notifiedRef.current.has(task.task_id)) return;
      notifiedRef.current.add(task.task_id);

      if (task.status === 'succeeded') {
        const res = task.result || {};
        if (task.kind === 'digest_trigger') {
          queryClient.invalidateQueries({ queryKey: ['digest-rules'] });
          queryClient.invalidateQueries({ queryKey: ['digest-runs'] });
          queryClient.invalidateQueries({ queryKey: ['items'] });
          queryClient.invalidateQueries({ queryKey: ['items-stats'] });
          const itemIds = Array.isArray(res.item_ids) ? res.item_ids : [];
          const passedIds = Array.isArray(res.passed_item_ids) ? res.passed_item_ids : [];
          const passedPart = passedIds.length > 0 ? `，落选 ${passedIds.length} 条` : '';
          toast(`「${task.target_name}」推送完成：入选 ${itemIds.length} 条${passedPart}`, 'success');
        } else if (task.kind === 'source_fetch') {
          queryClient.invalidateQueries({ queryKey: ['sources'] });
          queryClient.invalidateQueries({ queryKey: ['items'] });
          queryClient.invalidateQueries({ queryKey: ['items-stats'] });
          const inserted = Number(res.inserted ?? 0);
          const merged = Number(res.merged_duplicates ?? 0);
          const durMs = Number(res.duration_ms ?? 0);
          const durPart = durMs > 0 ? ` (${(durMs / 1000).toFixed(1)}s)` : '';
          toast(`「${task.target_name}」抓取完成：新增 ${inserted} 条，去重 ${merged} 条${durPart}`, 'success');
        } else if (task.kind === 'rag_backfill') {
          queryClient.invalidateQueries({ queryKey: ['rag-stats'] });
          const indexed = Number(res.indexed ?? 0);
          toast(`向量索引补全完成：新增 ${indexed} 条`, 'success');
        }
      } else if (task.status === 'failed') {
        const errText = task.error || '未知错误';
        if (task.kind === 'digest_trigger') {
          toast(`「${task.target_name}」推送失败：${errText}`, 'error');
        } else if (task.kind === 'source_fetch') {
          toast(`「${task.target_name}」抓取失败：${errText}`, 'error');
        } else if (task.kind === 'rag_backfill') {
          toast(`向量索引补全失败：${errText}`, 'error');
        }
      }
    },
    [queryClient, toast]
  );

  const registerTask = useCallback(
    (task: AsyncTaskInfo) => {
      if (task.status === 'running') {
        trackedRef.current.set(task.task_id, task);
      } else {
        handleFinishedTask(task);
      }
      syncUiFromTracked();
    },
    [handleFinishedTask, syncUiFromTracked]
  );

  // Hydrate any already-running backend tasks on startup & when returning from background (mobile/TMA)
  const syncRunningFromServer = useCallback(async () => {
    if (!enabled) return;
    try {
      const runningResp = await api.listTasks({ status: 'running', limit: 50 });
      for (const t of runningResp.items) {
        trackedRef.current.set(t.task_id, t);
      }

      // Also check any locally tracked tasks that might have finished while app was backgrounded
      const ids = Array.from(trackedRef.current.keys());
      if (ids.length > 0) {
        const batchResp = await api.listTasks({ ids });
        const byId = new Map(batchResp.items.map((t) => [t.task_id, t]));
        for (const id of ids) {
          const latest = byId.get(id);
          if (!latest) {
            trackedRef.current.delete(id);
          } else if (latest.status === 'running') {
            trackedRef.current.set(id, latest);
          } else {
            handleFinishedTask(latest);
          }
        }
      }
      syncUiFromTracked();
    } catch {
      // Ignore transient network hiccups
    }
  }, [enabled, handleFinishedTask, syncUiFromTracked]);

  useEffect(() => {
    if (!enabled) return;
    syncRunningFromServer();
    const onVisible = () => {
      if (document.visibilityState === 'visible') {
        syncRunningFromServer();
      }
    };
    document.addEventListener('visibilitychange', onVisible);
    return () => document.removeEventListener('visibilitychange', onVisible);
  }, [enabled, syncRunningFromServer]);

  const hasRunning =
    Object.keys(runningDigestRules).length > 0 ||
    Object.keys(runningSourceFetches).length > 0 ||
    runningRagBackfill !== null;

  // 1s UI elapsed timer + 2.5s batch status polling (only active while tasks are running)
  useEffect(() => {
    if (!enabled || !hasRunning) return;
    setNowMs(Date.now());
    const tickTimer = setInterval(() => setNowMs(Date.now()), 1000);
    const pollTimer = setInterval(async () => {
      const ids = Array.from(trackedRef.current.keys());
      if (ids.length === 0) return;
      try {
        const resp = await api.listTasks({ ids });
        const byId = new Map(resp.items.map((t) => [t.task_id, t]));
        let changed = false;
        for (const id of ids) {
          const latest = byId.get(id);
          if (!latest) {
            trackedRef.current.delete(id);
            changed = true;
          } else if (latest.status !== 'running') {
            handleFinishedTask(latest);
            changed = true;
          } else {
            trackedRef.current.set(id, latest);
          }
        }
        if (changed) syncUiFromTracked();
      } catch {
        // Keep polling on transient errors
      }
    }, 2500);

    return () => {
      clearInterval(tickTimer);
      clearInterval(pollTimer);
    };
  }, [enabled, hasRunning, handleFinishedTask, syncUiFromTracked]);

  const triggerDigestRule = useCallback(
    (rule: DigestRule) => {
      const lockKey = `digest:${rule.id}`;
      if (submittingRef.current.has(lockKey) || runningDigestRules[rule.id]) return;
      submittingRef.current.add(lockKey);
      // Immediate optimistic spinner before 202 returns
      setRunningDigestRules((prev) => ({ ...prev, [rule.id]: Date.now() }));

      api
        .triggerDigestRule(rule.id, true)
        .then((task) => registerTask(task))
        .catch((err: unknown) => {
          const msg = err instanceof Error ? err.message : '未知错误';
          toast(`「${rule.name}」推送失败：${msg}`, 'error');
          syncUiFromTracked();
        })
        .finally(() => {
          submittingRef.current.delete(lockKey);
        });
    },
    [registerTask, runningDigestRules, syncUiFromTracked, toast]
  );

  const fetchSourceNow = useCallback(
    (source: Source) => {
      const lockKey = `source:${source.id}`;
      if (submittingRef.current.has(lockKey) || runningSourceFetches[source.id]) return;
      submittingRef.current.add(lockKey);
      setRunningSourceFetches((prev) => ({ ...prev, [source.id]: Date.now() }));

      api
        .fetchSourceNow(source.id)
        .then((task) => registerTask(task))
        .catch((err: unknown) => {
          const msg = err instanceof Error ? err.message : '未知错误';
          toast(`「${source.name}」抓取失败：${msg}`, 'error');
          syncUiFromTracked();
        })
        .finally(() => {
          submittingRef.current.delete(lockKey);
        });
    },
    [registerTask, runningSourceFetches, syncUiFromTracked, toast]
  );

  const triggerRagBackfill = useCallback(
    (limit = 100) => {
      const lockKey = 'rag_backfill';
      if (submittingRef.current.has(lockKey) || runningRagBackfill !== null) return;
      submittingRef.current.add(lockKey);
      setRunningRagBackfill(Date.now());

      api
        .ragBackfill(limit)
        .then((task) => registerTask(task))
        .catch((err: unknown) => {
          const msg = err instanceof Error ? err.message : '未知错误';
          toast(`向量索引补全失败：${msg}`, 'error');
          syncUiFromTracked();
        })
        .finally(() => {
          submittingRef.current.delete(lockKey);
        });
    },
    [registerTask, runningRagBackfill, syncUiFromTracked, toast]
  );

  return (
    <TaskContext.Provider
      value={{
        runningDigestRules,
        runningSourceFetches,
        runningRagBackfill,
        nowMs,
        triggerDigestRule,
        fetchSourceNow,
        triggerRagBackfill,
      }}
    >
      {children}
    </TaskContext.Provider>
  );
}
