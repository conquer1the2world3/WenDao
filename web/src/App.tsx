import { useEffect, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Moon, Newspaper, Radio, Settings2, Sparkles, Sun } from 'lucide-react';
import { AuthGate } from './components/AuthGate';
import { DigestsTab } from './components/DigestsTab';
import { FeedTab } from './components/FeedTab';
import { ItemDetailModal } from './components/ItemDetailModal';
import { RagTab } from './components/RagTab';
import { SourcesTab } from './components/SourcesTab';
import { TaskProvider } from './components/TaskContext';
import { ToastProvider } from './components/Toast';
import { api } from './lib/api';
import {
  getTgWebApp,
  hapticLight,
  initTelegramMiniApp,
  isTelegramMiniApp,
  syncTelegramColors,
} from './lib/telegram';

type TabKey = 'feed' | 'rag' | 'sources' | 'digests';

const THEME_STORAGE = 'wendao_theme';

function getInitialTheme(): 'light' | 'dark' {
  try {
    const saved = localStorage.getItem(THEME_STORAGE);
    if (saved === 'light' || saved === 'dark') return saved;
  } catch {
    // ignore
  }
  const tgScheme = getTgWebApp()?.colorScheme;
  if (tgScheme === 'dark' || tgScheme === 'light') return tgScheme;
  if (typeof window !== 'undefined' && window.matchMedia('(prefers-color-scheme: dark)').matches) {
    return 'dark';
  }
  return 'light';
}

function Shell() {
  const queryClient = useQueryClient();
  const [theme, setTheme] = useState<'light' | 'dark'>(getInitialTheme);
  const [tab, setTab] = useState<TabKey>('feed');
  const [digestSubInitial, setDigestSubInitial] = useState<'rules' | 'runs'>('rules');
  const [detailItemId, setDetailItemId] = useState<string | null>(null);
  const [pendingRagQ, setPendingRagQ] = useState<string | null>(null);

  const inTma = isTelegramMiniApp();

  useEffect(() => {
    initTelegramMiniApp();
  }, []);

  useEffect(() => {
    document.documentElement.setAttribute('data-theme', theme);
    const metaTheme = document.querySelector('meta[name="theme-color"]');
    if (metaTheme) metaTheme.setAttribute('content', theme === 'dark' ? '#151210' : '#faf7f2');
    syncTelegramColors(theme);
    try {
      localStorage.setItem(THEME_STORAGE, theme);
    } catch {
      // ignore
    }
  }, [theme]);

  const authQuery = useQuery({
    queryKey: ['auth-me'],
    queryFn: () => api.getAuthMe(),
    retry: false,
  });

  const statsQuery = useQuery({
    queryKey: ['items-stats'],
    queryFn: () => api.getItemsStats(),
    enabled: Boolean(authQuery.data?.authenticated),
  });

  if (authQuery.isLoading) {
    return (
      <div
        className="min-h-[100dvh] flex flex-col items-center justify-center gap-3 px-6"
        style={{ background: 'var(--bg)', color: 'var(--text)' }}
      >
        <div
          className="w-11 h-11 rounded-2xl flex items-center justify-center font-editorial text-2xl font-bold"
          style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
        >
          ◈
        </div>
        <div className="text-xs" style={{ color: 'var(--text-3)' }}>
          正在连接 WenDao…
        </div>
      </div>
    );
  }

  if (authQuery.data && !authQuery.data.authenticated) {
    return (
      <AuthGate
        onAuthenticated={() => {
          queryClient.invalidateQueries({ queryKey: ['auth-me'] });
        }}
      />
    );
  }

  const navItems: Array<{ key: TabKey; label: string; icon: typeof Newspaper; badge?: number }> = [
    { key: 'feed', label: '信息流', icon: Newspaper, badge: statsQuery.data?.unread_total },
    { key: 'rag', label: '问 AI', icon: Sparkles },
    { key: 'sources', label: '信息源', icon: Radio },
    { key: 'digests', label: '推送', icon: Settings2 },
  ];

  function handleSelectTab(next: TabKey) {
    hapticLight();
    setTab(next);
    window.scrollTo({ top: 0, behavior: 'instant' as ScrollBehavior });
  }

  return (
    <TaskProvider enabled={Boolean(authQuery.data?.authenticated)}>
      <div
        className="min-h-[100dvh] flex flex-col lg:flex-row"
        style={{ background: 'var(--bg)', color: 'var(--text)' }}
      >
      {/* 移动端精简顶栏 */}
      <header
        className="lg:hidden sticky top-0 z-30 h-14 px-4 pt-safe flex items-center justify-between border-b shrink-0 backdrop-blur-md"
        style={{ background: 'var(--surface)', borderColor: 'var(--border-soft)' }}
      >
        <div className="flex items-center gap-2">
          <span className="font-editorial text-lg font-bold" style={{ color: 'var(--accent)' }}>
            ◈
          </span>
          <span className="font-editorial text-base font-bold tracking-wide">WenDao</span>
          {inTma && (
            <span
              className="text-[11px] px-1.5 py-0.5 rounded-md font-medium"
              style={{ background: 'var(--accent-soft)', color: 'var(--accent-text)' }}
            >
              TMA
            </span>
          )}
        </div>

        <button
          type="button"
          onClick={() => {
            hapticLight();
            setTheme((t) => (t === 'dark' ? 'light' : 'dark'));
          }}
          aria-label="切换浅色或夜间模式"
          className="w-10 h-10 rounded-xl flex items-center justify-center cursor-pointer"
          style={{ background: 'var(--surface-2)', color: 'var(--text)' }}
        >
          {theme === 'dark' ? <Sun className="w-4 h-4" /> : <Moon className="w-4 h-4" />}
        </button>
      </header>

      {/* 桌面端固定左侧导航栏 (>= 1024px) */}
      <aside
        className="hidden lg:flex lg:flex-col lg:w-64 lg:fixed lg:inset-y-0 lg:left-0 border-r z-30"
        style={{ background: 'var(--surface)', borderColor: 'var(--border-soft)' }}
      >
        <div
          className="px-5 py-5 flex items-center justify-between border-b"
          style={{ borderColor: 'var(--border-soft)' }}
        >
          <div className="flex items-center gap-2">
            <span className="font-editorial text-xl font-bold" style={{ color: 'var(--accent)' }}>
              ◈
            </span>
            <div>
              <div className="font-editorial text-base font-bold leading-tight">WenDao · 问道</div>
              <div className="text-[11px]" style={{ color: 'var(--text-3)' }}>
                AI 订阅与知识脉搏
              </div>
            </div>
          </div>
          <button
            type="button"
            onClick={() => setTheme((t) => (t === 'dark' ? 'light' : 'dark'))}
            aria-label="切换主题"
            className="w-9 h-9 rounded-xl flex items-center justify-center cursor-pointer"
            style={{ background: 'var(--surface-2)', color: 'var(--text)' }}
          >
            {theme === 'dark' ? <Sun className="w-4 h-4" /> : <Moon className="w-4 h-4" />}
          </button>
        </div>

        <nav className="flex-1 p-3 space-y-1">
          {navItems.map((item) => {
            const Icon = item.icon;
            const active = tab === item.key;
            return (
              <button
                key={item.key}
                type="button"
                onClick={() => handleSelectTab(item.key)}
                className="w-full px-3.5 py-2.5 rounded-xl flex items-center gap-3 text-sm font-medium cursor-pointer transition"
                style={{
                  background: active ? 'var(--accent-soft)' : 'transparent',
                  color: active ? 'var(--accent)' : 'var(--text-2)',
                }}
              >
                <Icon className="w-4 h-4" />
                <span>{item.label}</span>
                {item.badge && item.badge > 0 ? (
                  <span
                    className="ml-auto text-xs px-2 py-0.5 rounded-full font-semibold"
                    style={{ background: 'var(--accent)', color: '#ffffff' }}
                  >
                    {item.badge}
                  </span>
                ) : null}
              </button>
            );
          })}
        </nav>

        {/* 桌面侧栏底部统计 */}
        <div
          className="px-4 py-4 border-t grid grid-cols-3 text-center"
          style={{ borderColor: 'var(--border-soft)' }}
        >
          <div>
            <div className="font-editorial text-lg font-bold" style={{ color: 'var(--accent)' }}>
              {statsQuery.data?.today_pushed ?? '-'}
            </div>
            <div className="text-[11px]" style={{ color: 'var(--text-3)' }}>
              今日推送
            </div>
          </div>
          <div>
            <div className="font-editorial text-lg font-bold" style={{ color: 'var(--accent)' }}>
              {statsQuery.data?.active_sources ?? '-'}
            </div>
            <div className="text-[11px]" style={{ color: 'var(--text-3)' }}>
              活跃源
            </div>
          </div>
          <div>
            <div className="font-editorial text-lg font-bold" style={{ color: 'var(--accent)' }}>
              {statsQuery.data?.read_total ?? '-'}
            </div>
            <div className="text-[11px]" style={{ color: 'var(--text-3)' }}>
              已读
            </div>
          </div>
        </div>
      </aside>

      {/* 主内容区域（手机满宽，桌面居中 760px 阅读列） */}
      <main className="flex-1 lg:pl-64 pb-20 lg:pb-6">
        <div className="max-w-[760px] mx-auto w-full">
          {tab === 'feed' && (
            <FeedTab
              onOpenItem={(id) => setDetailItemId(id)}
              onJumpToRuns={() => {
                setDigestSubInitial('runs');
                setTab('digests');
              }}
            />
          )}
          {tab === 'rag' && (
            <RagTab
              pendingQuestion={pendingRagQ}
              onConsumePending={() => setPendingRagQ(null)}
              onOpenItem={(id) => setDetailItemId(id)}
            />
          )}
          {tab === 'sources' && <SourcesTab />}
          {tab === 'digests' && (
            <DigestsTab
              key={digestSubInitial}
              initialSubTab={digestSubInitial}
              onOpenItem={(id) => setDetailItemId(id)}
              authType={authQuery.data?.auth_type || 'open'}
              onLogout={() => {
                queryClient.clear();
                queryClient.invalidateQueries({ queryKey: ['auth-me'] });
              }}
            />
          )}
        </div>
      </main>

      {/* 移动端底部固定 4 Tab 导航栏 */}
      <nav
        className="lg:hidden fixed bottom-0 left-0 right-0 z-30 border-t px-2 pt-1.5 pb-safe grid grid-cols-4 gap-1 backdrop-blur-md"
        style={{ background: 'var(--surface)', borderColor: 'var(--border-soft)' }}
      >
        {navItems.map((item) => {
          const Icon = item.icon;
          const active = tab === item.key;
          return (
            <button
              key={item.key}
              type="button"
              onClick={() => handleSelectTab(item.key)}
              className="relative flex flex-col items-center justify-center py-1.5 rounded-xl cursor-pointer transition min-h-[48px]"
              style={{
                background: active ? 'var(--accent-soft)' : 'transparent',
                color: active ? 'var(--accent)' : 'var(--text-3)',
              }}
            >
              <Icon className="w-5 h-5" />
              <span className="text-[11px] font-medium mt-0.5">{item.label}</span>
              {item.badge && item.badge > 0 ? (
                <span
                  className="absolute top-1 right-3 min-w-[16px] h-4 px-1 rounded-full text-[10px] font-bold flex items-center justify-center"
                  style={{ background: 'var(--accent)', color: '#ffffff' }}
                >
                  {item.badge > 99 ? '99+' : item.badge}
                </span>
              ) : null}
            </button>
          );
        })}
      </nav>

      {/* 全局文章/播客差异化详情页 */}
      <ItemDetailModal
        itemId={detailItemId}
        onClose={() => setDetailItemId(null)}
        onOpenItem={(id) => setDetailItemId(id)}
        onAskAi={(q) => {
          setPendingRagQ(q);
          setTab('rag');
        }}
      />
    </div>
    </TaskProvider>
  );
}

export default function App() {
  return (
    <ToastProvider>
      <Shell />
    </ToastProvider>
  );
}
