'use client';

import { useEffect, useRef, useState } from 'react';
import Link from 'next/link';
import { accountAPI, type MyLimits } from '../api-client';
import { setTheme, useTheme } from '../lib/theme';
import { timeUntil } from '../lib/time';
import { useEscape } from '../lib/useEscape';

function RequestsLeft({ requests }: { requests: MyLimits['requests'] }) {
  const { limit, left, next_at, blocked_until } = requests;
  if (limit === null || left === null) return null;
  const hourly = !!blocked_until && left > 0;
  return (
    <div className="px-3 py-2.5" title="Each request comes back 24 hours after you use it.">
      <div className="flex items-baseline justify-between text-sm">
        <span className="text-fg">Requests left today</span>
        <span className={`font-semibold tabular-nums ${left === 0 ? 'text-warning' : 'text-fg'}`}>{left} of {limit}</span>
      </div>
      <div className="mt-2 h-1.5 rounded-full overflow-hidden" style={{ background: 'var(--bg-active)' }}>
        <div className="h-full rounded-full" style={{ width: `${(left / limit) * 100}%`, background: 'var(--accent)' }} />
      </div>
      {(hourly || (next_at && left < limit)) && (
        <p className={`mt-1.5 text-xs ${hourly ? 'text-warning' : 'text-fg-muted'}`}>
          {hourly ? `Hourly limit reached, try again ${timeUntil(blocked_until!)}` : `Next one back ${timeUntil(next_at!)}`}
        </p>
      )}
    </div>
  );
}

/** The user's name at the bottom of the sidebar. Opens a menu with their requests left, the theme and logging out. */
export function ProfileMenu({ user, onLogout }: { user: { name?: string; email?: string } | null; onLogout: () => void }) {
  const [open, setOpen] = useState(false);
  const [limits, setLimits] = useState<MyLimits | null>(null);
  const [failed, setFailed] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  const buttonRef = useRef<HTMLButtonElement>(null);
  const theme = useTheme();
  useEscape(open, () => { setOpen(false); buttonRef.current?.focus(); });

  useEffect(() => {
    if (!open) return;
    // Asked for each time it opens, so the count is current
    setFailed(false);
    accountAPI.getLimits().then(setLimits).catch(() => setFailed(true));
    const onDown = (e: MouseEvent) => { if (!ref.current?.contains(e.target as Node)) setOpen(false); };
    document.addEventListener('mousedown', onDown);
    return () => document.removeEventListener('mousedown', onDown);
  }, [open]);

  return (
    <div ref={ref} className="relative">
      {open && (
        <div className="profile-menu" id="profile-menu">
          <p className="px-3 pt-2 pb-2.5 text-xs text-fg-muted truncate" title={user?.email}>{user?.email}</p>
          <div className="divider !my-0" />
          {limits ? <RequestsLeft requests={limits.requests} /> : !failed && <div className="skeleton h-12 m-3" />}
          <div className="flex items-center justify-between px-3 py-2.5 text-sm text-fg">
            Theme
            <div className="flex rounded-lg p-0.5" style={{ background: 'var(--bg-active)' }}>
              {(['light', 'dark'] as const).map(option => (
                <button
                  key={option} type="button" onClick={() => setTheme(option)} aria-pressed={theme === option}
                  className="px-2.5 py-1 rounded-md text-xs font-medium transition-colors"
                  style={theme === option
                    ? { background: 'var(--bg-surface)', color: 'var(--text-primary)', boxShadow: 'var(--shadow-sm)' }
                    : { color: 'var(--text-secondary)' }}
                >
                  {option === 'light' ? 'Light' : 'Dark'}
                </button>
              ))}
            </div>
          </div>
          <div className="divider !my-1" />
          <Link href="/connect" onClick={() => setOpen(false)} className="profile-menu-item">
            <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M8 9l-3 3 3 3m8-6l3 3-3 3M13.5 6l-3 12" />
            </svg>
            Connect your editor
          </Link>
          {limits?.can_open_admin && (
            <Link href="/admin" onClick={() => setOpen(false)} className="profile-menu-item">
              <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2}
                  d="M9 12l2 2 4-4m5.6-4A12 12 0 0112 3a12 12 0 01-8.6 3A12 12 0 003 9c0 5.6 3.8 10.3 9 11.6 5.2-1.3 9-6 9-11.6 0-1-.1-2-.4-3z" />
              </svg>
              Admin
            </Link>
          )}
          <button type="button" onClick={onLogout} className="profile-menu-item">
            <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2}
                d="M17 16l4-4m0 0l-4-4m4 4H7m6 4v1a3 3 0 01-3 3H6a3 3 0 01-3-3V7a3 3 0 013-3h4a3 3 0 013 3v1" />
            </svg>
            Log out
          </button>
        </div>
      )}

      <button
        ref={buttonRef} type="button" onClick={() => setOpen(o => !o)}
        aria-expanded={open} aria-controls="profile-menu" className="profile-button"
      >
        <span
          className="w-8 h-8 rounded-full flex items-center justify-center shrink-0 text-sm font-semibold"
          style={{ background: 'var(--accent-light)', color: 'var(--text-accent)', border: '1px solid var(--border-hover)' }}
        >
          {user?.name?.[0]?.toUpperCase() || 'U'}
        </span>
        <span className="flex-1 min-w-0 truncate text-left text-sm font-medium text-fg">{user?.name || 'User'}</span>
        <svg className="w-4 h-4 mr-1 shrink-0 text-fg-muted" fill="currentColor" viewBox="0 0 24 24" aria-hidden="true">
          <circle cx="5" cy="12" r="1.75" /><circle cx="12" cy="12" r="1.75" /><circle cx="19" cy="12" r="1.75" />
        </svg>
      </button>
    </div>
  );
}
