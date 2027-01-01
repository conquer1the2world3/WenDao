/**
 * Safe Telegram Mini App (WebApp) bridge.
 * Gracefully degrades to no-op in regular mobile/desktop browsers.
 */

interface TgWebApp {
  initData?: string;
  initDataUnsafe?: {
    user?: {
      id: number;
      username?: string;
      first_name?: string;
      last_name?: string;
    };
  };
  colorScheme?: 'light' | 'dark';
  platform?: string;
  ready?: () => void;
  expand?: () => void;
  setHeaderColor?: (color: string) => void;
  setBackgroundColor?: (color: string) => void;
  openLink?: (url: string) => void;
  BackButton?: {
    show: () => void;
    hide: () => void;
    onClick: (cb: () => void) => void;
    offClick: (cb: () => void) => void;
  };
  HapticFeedback?: {
    impactOccurred?: (style: 'light' | 'medium' | 'heavy' | 'rigid' | 'soft') => void;
    notificationOccurred?: (type: 'error' | 'success' | 'warning') => void;
  };
}

declare global {
  interface Window {
    Telegram?: {
      WebApp?: TgWebApp;
    };
  }
}

export function getTgWebApp(): TgWebApp | null {
  if (typeof window === 'undefined') return null;
  const wa = window.Telegram?.WebApp;
  if (!wa) return null;
  return wa;
}

export function isTelegramMiniApp(): boolean {
  const wa = getTgWebApp();
  return Boolean(wa && wa.initData && wa.initData.length > 0);
}

export function getTelegramInitData(): string {
  return getTgWebApp()?.initData || '';
}

export function initTelegramMiniApp(): void {
  const wa = getTgWebApp();
  if (!wa) return;
  try {
    wa.ready?.();
    wa.expand?.();
  } catch {
    // Ignore outside Telegram
  }
}

export function syncTelegramColors(theme: 'light' | 'dark'): void {
  const wa = getTgWebApp();
  if (!wa || !isTelegramMiniApp()) return;
  const surface = theme === 'dark' ? '#1e1a17' : '#ffffff';
  const bg = theme === 'dark' ? '#151210' : '#faf7f2';
  try {
    wa.setHeaderColor?.(surface);
    wa.setBackgroundColor?.(bg);
  } catch {
    // Ignore older TG clients
  }
}

export function hapticLight(): void {
  try {
    getTgWebApp()?.HapticFeedback?.impactOccurred?.('light');
  } catch {
    // no-op
  }
}

export function openExternalUrl(url: string): void {
  if (!url) return;
  const wa = getTgWebApp();
  if (wa && isTelegramMiniApp() && wa.openLink) {
    try {
      wa.openLink(url);
      return;
    } catch {
      // fallback
    }
  }
  window.open(url, '_blank', 'noopener,noreferrer');
}
