'use client';

/**
 * Admin-only: what is left of today's AI quotas and when they come back (backend/usage_store.py).
 * Access is enforced by the API (users.role = ADMIN); this page only displays what it returns.
 */
import { useCallback, useEffect, useState } from 'react';
import { useRouter } from 'next/navigation';
import Link from 'next/link';
import { adminAPI, type AdminQuota } from '../../api-client';
import { LoadingScreen } from '../../components/LoadingScreen';
import { ThemeToggle } from '../../components/ThemeToggle';

const REFRESH_MS = 60_000;

/** "1:30 PM today (in 5h 12m)", in the viewer's own time zone. */
function when(iso: string): string {
  const at = new Date(iso);
  const minutes = Math.max(0, Math.round((at.getTime() - Date.now()) / 60_000));
  const wait = minutes >= 60 ? `${Math.floor(minutes / 60)}h ${minutes % 60}m` : `${minutes}m`;
  const day = at.toDateString() === new Date().toDateString() ? 'today' : 'tomorrow';
  return `${at.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })} ${day} (in ${wait})`;
}

function QuotaBar({ label, used, limit, remaining, note }: {
  label: string; used: number; limit: number; remaining: number; note: string;
}) {
  const left = remaining / limit;
  const color = left <= 0.1 ? 'var(--danger)' : left <= 0.3 ? 'var(--warning)' : 'var(--success)';
  return (
    <div>
      <div className="flex items-baseline justify-between gap-3">
        <h3 className="text-sm font-semibold">{label}</h3>
        <span className="text-xs text-fg-secondary">{used.toLocaleString()} of {limit.toLocaleString()} used</span>
      </div>
      <p className="mt-1 text-2xl font-semibold" style={{ color }}>
        {remaining.toLocaleString()} <span className="text-sm font-normal text-fg-secondary">left</span>
      </p>
      <div
        className="mt-2 h-2 rounded-full overflow-hidden bg-subtle"
        role="progressbar" aria-label={`${label} used`} aria-valuemin={0} aria-valuemax={limit} aria-valuenow={limit - remaining}
      >
        <div className="h-full rounded-full" style={{ width: `${Math.min(100, (1 - left) * 100)}%`, background: color }} />
      </div>
      <p className="mt-2 text-xs text-fg-muted">{note}</p>
    </div>
  );
}

export default function AdminPage() {
  const router = useRouter();
  const [quota, setQuota] = useState<AdminQuota | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setQuota(await adminAPI.getQuota());
      setError(null);
    } catch (e: any) {
      setError(e?.response?.status === 403 ? 'This page is for admins only.' : 'Could not load the quotas. Please try again.');
    }
  }, []);

  useEffect(() => {
    if (!localStorage.getItem('token')) { router.push('/'); return; }
    load();
    const timer = setInterval(load, REFRESH_MS);
    return () => clearInterval(timer);
  }, [router, load]);

  if (!quota && !error) return <LoadingScreen label="Loading quotas" />;

  const groq = quota?.groq;
  return (
    <div className="min-h-screen bg-canvas text-fg">
      <header className="flex items-center justify-between px-6 py-4 border-b border-line">
        <div className="flex items-center gap-3">
          <Link href="/dashboard" className="text-sm text-fg-secondary">&larr; Dashboard</Link>
          <h1 className="text-lg font-semibold">Admin</h1>
        </div>
        <div className="flex items-center gap-3">
          <Link href="/admin/evals" className="text-sm text-accent">Online evaluations</Link>
          <ThemeToggle />
        </div>
      </header>

      <main className="max-w-5xl mx-auto px-6 py-6 space-y-5">
        <div className="flex items-center justify-between">
          <h2 className="text-base font-semibold">AI quota today</h2>
          <button onClick={load} className="btn-secondary text-xs">Refresh</button>
        </div>
        {error && <div className="card p-4 text-sm text-danger" role="alert">{error}</div>}

        {quota && (
          <div className="grid gap-5 md:grid-cols-2 items-start">
            <section className="card p-5 space-y-5">
              <div>
                <p className="font-semibold">Google embeddings</p>
                <p className="text-xs text-fg-muted">{quota.embeddings.model} &middot; indexing uses one per piece of code, each question one</p>
              </div>
              <QuotaBar
                label="Embeddings" {...quota.embeddings}
                note={`${quota.embeddings.exhausted ? 'Google says today’s quota is used up. ' : ''}Full again at ${when(quota.embeddings.resets_at)}.`}
              />
            </section>

            <section className="card p-5 space-y-5">
              <div>
                <p className="font-semibold">Groq</p>
                <p className="text-xs text-fg-muted">{groq ? groq.model : 'Not the AI provider in use right now.'}</p>
              </div>
              {groq && (
                <>
                  <QuotaBar
                    label="Requests" {...groq.requests}
                    note={(groq.requests.full_at ? `Refills steadily, full again at ${when(groq.requests.full_at)}. ` : 'Nothing used. ')
                      + (groq.requests.reported_at ? 'Reported by Groq.' : 'Counted by Adra-AI until Groq’s next reply.')}
                  />
                  <QuotaBar
                    label="Tokens" {...groq.tokens}
                    note={(groq.tokens.full_at ? `Refills steadily, full again at ${when(groq.tokens.full_at)}. ` : 'Nothing used. ')
                      + 'Counted by Adra-AI.'}
                  />
                </>
              )}
            </section>

            {quota.backup && (
              <section className="card p-5 space-y-5">
                <div>
                  <p className="font-semibold">Gemini backup</p>
                  <p className="text-xs text-fg-muted">{quota.backup.model}, used when a request is too large for Groq, or Groq&rsquo;s day is used up</p>
                </div>
                <QuotaBar label="Requests" {...quota.backup} note={`Full again at ${when(quota.backup.resets_at)}. Counted by Adra-AI, without the online evaluations.`} />
              </section>
            )}
          </div>
        )}

        <p className="text-xs text-fg-muted">
          Numbers counted by Adra-AI leave out anything else using the same keys. The providers&rsquo; own pages:{' '}
          <a className="text-accent underline" href="https://aistudio.google.com/rate-limit" target="_blank" rel="noopener noreferrer">Google AI Studio</a>,{' '}
          <a className="text-accent underline" href="https://console.groq.com/settings/limits" target="_blank" rel="noopener noreferrer">Groq limits</a>.
        </p>
      </main>
    </div>
  );
}
