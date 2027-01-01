import React, { useState } from 'react';
import { KeyRound, ShieldCheck } from 'lucide-react';
import { api, setStoredApiKey } from '../lib/api';
import { isTelegramMiniApp } from '../lib/telegram';

interface AuthGateProps {
  onAuthenticated: () => void;
}

export function AuthGate({ onAuthenticated }: AuthGateProps) {
  const [apiKey, setApiKey] = useState('');
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const inTma = isTelegramMiniApp();

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    const trimmed = apiKey.trim();
    if (!trimmed) {
      setError('请输入访问密钥');
      return;
    }
    setLoading(true);
    setError('');
    try {
      const me = await api.getAuthMe(trimmed);
      if (me.authenticated) {
        setStoredApiKey(trimmed);
        onAuthenticated();
      } else {
        setError('密钥无效，请核对后端 .env 中的 API_KEYS');
      }
    } catch {
      setError('无法连接后端服务，请检查服务是否在线');
    } finally {
      setLoading(false);
    }
  }

  return (
    <div
      className="min-h-[100dvh] flex items-center justify-center px-5 py-10"
      style={{ background: 'var(--bg)', color: 'var(--text)' }}
    >
      <div
        className="w-full max-w-sm rounded-3xl p-6 border space-y-5 shadow-lg"
        style={{ background: 'var(--surface)', borderColor: 'var(--border)' }}
      >
        <div className="space-y-1.5 text-center">
          <div
            className="w-12 h-12 rounded-2xl mx-auto flex items-center justify-center font-editorial text-2xl font-bold"
            style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
          >
            ◈
          </div>
          <h1 className="font-editorial text-2xl font-bold tracking-tight pt-1">WenDao · 问道</h1>
          <p className="text-xs leading-relaxed" style={{ color: 'var(--text-3)' }}>
            {inTma
              ? '当前 Telegram 账号不在白名单内，或可输入访问密钥继续'
              : '个人 AI 信息脉搏 · 首次访问请输入 API 密钥解锁'}
          </p>
        </div>

        <form onSubmit={handleSubmit} className="space-y-3.5">
          <div className="space-y-1.5">
            <label className="text-xs font-medium flex items-center gap-1.5" style={{ color: 'var(--text-2)' }}>
              <KeyRound className="w-3.5 h-3.5" />
              访问密钥 (X-API-Key)
            </label>
            <input
              type="password"
              value={apiKey}
              onChange={(e) => setApiKey(e.target.value)}
              placeholder="输入 .env 中配置的 API Key"
              autoFocus
              className="w-full px-3.5 py-3 rounded-xl border outline-none"
              style={{
                background: 'var(--bg)',
                borderColor: error ? 'var(--err-text)' : 'var(--border)',
                color: 'var(--text)',
              }}
            />
            {error && (
              <p className="text-xs" style={{ color: 'var(--err-text)' }}>
                {error}
              </p>
            )}
          </div>

          <button
            type="submit"
            disabled={loading}
            className="w-full py-3 rounded-xl text-sm font-semibold cursor-pointer transition disabled:opacity-60 flex items-center justify-center gap-1.5"
            style={{ background: 'var(--accent)', color: '#ffffff' }}
          >
            <ShieldCheck className="w-4 h-4" />
            {loading ? '验证中…' : '验证并进入'}
          </button>
        </form>

        <p className="text-xs text-center leading-relaxed" style={{ color: 'var(--text-3)' }}>
          密钥仅保存在本设备浏览器本地；在授权的 Telegram 账号内打开 Mini App 可自动免密进入。
        </p>
      </div>
    </div>
  );
}
