'use client';

/**
 * Admin-only: what is left of today's AI quotas and when they come back (backend/usage_store.py).
 * Access is enforced by the API (users.role = ADMIN); this page only displays what it returns.
 */
import { useCallback, useEffect, useState } from 'react';
import { useRouter } from 'next/navigation';
import { adminAPI, type AdminQuota } from '../../api-client';
import { AdminLayout } from '../../components/AdminLayout';
import { LoadingScreen } from '../../components/LoadingScreen';

const REFRESH_MS = 60_000;

interface Quota {
  name: string;        // in a sentence: "Groq requests"
  unit: string;
  limit: number;
  remaining: number;
  fullAt: string | null;   // null: nothing used
}

interface Provider {
  job: string;         // what the app uses it for
  model: string;
  note: string;
  quotas: Quota[];
}

const clock = (at: Date) => at.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });

/** "in 5h 12m, at 1:30 PM" in the viewer's own time zone */
function fullAgain(iso: string): string {
  const at = new Date(iso);
  const minutes = Math.max(0, Math.round((at.getTime() - Date.now()) / 60_000));
  const wait = minutes >= 60 ? `${Math.floor(minutes / 60)}h ${minutes % 60}m` : `${minutes}m`;
  return `Full again in ${wait}, at ${clock(at)}`;
}

const share = (quota: Quota) => quota.remaining / quota.limit;
const level = (quota: Quota) => (share(quota) <= 0.1 ? 'danger' : share(quota) <= 0.3 ? 'warning' : 'success');

function providers({ embeddings, groq, backup }: AdminQuota): Provider[] {
  const all: Provider[] = [];
  if (groq) all.push({
    job: 'Answers, edits and builds', model: `Groq, ${groq.model}`,
    note: 'A question takes 1 request. An edit or a build takes 2 or more, plus 1 per file.',
    quotas: [
      { name: 'Groq requests', unit: 'Requests', limit: groq.requests.limit, remaining: groq.requests.remaining, fullAt: groq.requests.full_at },
      { name: 'Groq tokens', unit: 'Tokens', limit: groq.tokens.limit, remaining: groq.tokens.remaining, fullAt: groq.tokens.full_at },
    ],
  });
  if (backup) all.push({
    job: 'Backup', model: `Google, ${backup.model}`,
    note: 'Takes over when a request is too large for Groq, or when Groq is used up or down.',
    quotas: [{ name: 'the backup', unit: 'Requests', limit: backup.limit, remaining: backup.remaining, fullAt: backup.used ? backup.resets_at : null }],
  });
  all.push({
    job: 'Code search', model: `Google, ${embeddings.model}`,
    note: 'Indexing a repository takes 1 per piece of code. A question takes 1.',
    quotas: [{ name: 'code search', unit: 'Embeddings', limit: embeddings.limit, remaining: embeddings.remaining, fullAt: embeddings.remaining < embeddings.limit ? embeddings.resets_at : null }],
  });
  return all;
}

/** The one thing to know, in a sentence. */
function summary(all: Provider[]): string {
  const quotas = all.flatMap(provider => provider.quotas);
  const gone = quotas.filter(q => q.remaining <= 0).map(q => q.name);
  const low = quotas.filter(q => q.remaining > 0 && share(q) <= 0.3).map(q => q.name);
  const list = (names: string[]) => names.join(names.length === 2 ? ' and ' : ', ');
  const sentence = (text: string) => text[0].toUpperCase() + text.slice(1);
  if (gone.length) return `Used up for now: ${list(gone)}.${low.length ? ` Running low: ${list(low)}.` : ''}`;
  if (low.length) return sentence(`${list(low)} ${low.length > 1 || low[0].endsWith('s') ? 'are' : 'is'} running low.`);
  return 'There is plenty left of everything.';
}

function QuotaRow({ quota }: { quota: Quota }) {
  const { unit, limit, remaining, fullAt } = quota;
  return (
    <div className="quota-row">
      <h3 className="text-sm font-medium text-fg">{unit}</h3>
      <div
        className="quota-bar" role="progressbar" aria-label={`${unit} left`} aria-valuemin={0} aria-valuemax={limit} aria-valuenow={remaining}
      >
        <div style={{ width: `${Math.min(100, share(quota) * 100)}%`, background: `var(--${level(quota)})` }} />
      </div>
      <p className="quota-number">
        <span className="text-lg font-semibold text-fg">{remaining.toLocaleString()}</span> of {limit.toLocaleString()} left
      </p>
      <p className="quota-when">{fullAt ? fullAgain(fullAt) : 'Nothing used'}</p>
    </div>
  );
}

export default function AdminPage() {
  const router = useRouter();
  const [quota, setQuota] = useState<AdminQuota | null>(null);
  const [updated, setUpdated] = useState<Date | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setQuota(await adminAPI.getQuota());
      setUpdated(new Date());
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
  const all = quota ? providers(quota) : [];

  return (
    <AdminLayout>
      <div className="flex flex-wrap items-center justify-between gap-x-6 gap-y-3">
        <h2 className="text-lg font-semibold">{quota ? summary(all) : 'AI quota'}</h2>
        <div className="flex items-center gap-3 text-sm text-fg-secondary">
          {updated && `Updated at ${clock(updated)}`}
          <button onClick={load} className="btn-secondary !px-4 !py-2">Refresh</button>
        </div>
      </div>
      {error && <p className="mt-4 text-sm text-danger" role="alert">{error}</p>}

      {all.map(({ job, model, note, quotas }) => (
        <section key={job} className="mt-10">
          <div className="flex flex-wrap items-baseline justify-between gap-x-6 pb-3 border-b border-line">
            <h2 className="text-base font-semibold">{job}</h2>
            <p className="text-sm text-fg-secondary">{model}</p>
          </div>
          {quotas.map(quota => <QuotaRow key={quota.unit} quota={quota} />)}
          <p className="mt-3 text-sm leading-relaxed text-fg-secondary">{note}</p>
        </section>
      ))}

      {quota && (
        <p className="mt-12 pt-5 border-t border-line text-sm leading-relaxed text-fg-secondary">
          Groq reports its own requests{quota.groq?.requests.reported_at ? '' : ' (none yet since the server started, so these are counted here)'}.
          Everything else is counted by Adra-AI, so other apps using the same keys are not included. For the official numbers, see{' '}
          <a className="text-accent underline" href="https://console.groq.com/settings/limits" target="_blank" rel="noopener noreferrer">Groq limits</a> and{' '}
          <a className="text-accent underline" href="https://aistudio.google.com/rate-limit" target="_blank" rel="noopener noreferrer">Google AI Studio</a>.
        </p>
      )}
    </AdminLayout>
  );
}
