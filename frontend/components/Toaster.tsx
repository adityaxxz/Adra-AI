'use client';

import { useEffect, useState } from 'react';
import { dismissToast, onToasts, type Toast } from '../lib/toast';

export function Toaster() {
  const [toasts, setToasts] = useState<Toast[]>([]);
  useEffect(() => onToasts(setToasts), []);

  return (
    <div className="fixed bottom-24 right-4 sm:right-6 z-[60] flex flex-col gap-2 w-80 max-w-[calc(100vw-2rem)]" aria-live="polite">
      {toasts.map(t => (
        <div
          key={t.id}
          role={t.kind === 'error' ? 'alert' : 'status'}
          className="flex items-start gap-3 rounded-lg px-4 py-3 text-sm text-fg animate-fade-in"
          style={{
            background: 'var(--bg-elevated)',
            border: `1px solid var(--${t.kind === 'error' ? 'danger' : 'success'}-border)`,
            boxShadow: 'var(--shadow-md)',
          }}
        >
          <span className="flex-1">{t.message}</span>
          <button onClick={() => dismissToast(t.id)} aria-label="Dismiss" className="text-fg-muted hover:text-fg">✕</button>
        </div>
      ))}
    </div>
  );
}
