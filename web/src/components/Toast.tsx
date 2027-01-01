import React, { createContext, useCallback, useContext, useState } from 'react';

interface ToastMessage {
  id: number;
  text: string;
  tone?: 'default' | 'success' | 'error';
}

interface ToastContextValue {
  toast: (text: string, tone?: 'default' | 'success' | 'error') => void;
}

const ToastContext = createContext<ToastContextValue>({ toast: () => {} });

export function useToast() {
  return useContext(ToastContext);
}

export function ToastProvider({ children }: { children: React.ReactNode }) {
  const [items, setItems] = useState<ToastMessage[]>([]);

  const dismiss = useCallback((id: number) => {
    setItems((prev) => prev.filter((t) => t.id !== id));
  }, []);

  const toast = useCallback((text: string, tone: 'default' | 'success' | 'error' = 'default') => {
    const id = Date.now() + Math.random();
    const duration = tone === 'error' ? 5000 : tone === 'success' ? 4000 : 2800;
    setItems((prev) => [...prev.slice(-3), { id, text, tone }]);
    setTimeout(() => {
      setItems((prev) => prev.filter((t) => t.id !== id));
    }, duration);
  }, []);

  return (
    <ToastContext.Provider value={{ toast }}>
      {children}
      <div className="fixed bottom-20 lg:bottom-8 left-1/2 -translate-x-1/2 z-[70] flex flex-col items-center gap-2 pointer-events-none px-4 w-full max-w-sm">
        {items.map((item) => (
          <button
            key={item.id}
            type="button"
            onClick={() => dismiss(item.id)}
            className="pointer-events-auto px-4 py-2.5 rounded-2xl text-xs font-medium shadow-lg text-center max-w-full break-words cursor-pointer"
            style={{
              background:
                item.tone === 'error'
                  ? 'var(--err-text)'
                  : item.tone === 'success'
                    ? 'var(--ok-text)'
                    : 'var(--text)',
              color: item.tone === 'default' ? 'var(--bg)' : '#ffffff',
            }}
          >
            {item.text}
          </button>
        ))}
      </div>
    </ToastContext.Provider>
  );
}
