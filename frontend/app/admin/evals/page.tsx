'use client';

/**
 * Admin-only view of the online evals (§2.5 "Online evals + feedback loop"): the LLM judge's verdicts on a
 * 1-in-10 sample of real runs plus every thumbs-down, with a 7-day summary per mode. Scores are for the owner,
 * never shown to users. Access is enforced by the API (users.role = ADMIN); this page only displays what it returns.
 */
import { useEffect, useState } from 'react';
import { useRouter } from 'next/navigation';
import { adminAPI, type AdminEvalItem, type AdminEvalSummary } from '../../../api-client';
import { AdminLayout } from '../../../components/AdminLayout';
import { LoadingScreen } from '../../../components/LoadingScreen';

const MODE_LABEL: Record<string, string> = {
  question_answering: 'Question',
  editing: 'Edit',
  generation: 'Build',
};

function why(item: AdminEvalItem): string {
  if (item.trigger === 'thumbs_down') return 'The user rated it down';
  return item.user_rating ? `Random sample, the user rated it ${item.user_rating}` : 'Random sample';
}

function percent(value: number | null) {
  return value === null ? '-' : `${Math.round(value * 100)}%`;
}

function Verdict({ passed }: { passed: boolean | null }) {
  if (passed === null) return <span className="badge badge-zinc">Not judged</span>;
  return <span className={`badge ${passed ? 'badge-green' : 'badge-red'}`}>{passed ? 'Passed' : 'Failed'}</span>;
}

export default function AdminEvalsPage() {
  const router = useRouter();
  const [items, setItems] = useState<AdminEvalItem[]>([]);
  const [summary, setSummary] = useState<AdminEvalSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [open, setOpen] = useState<string | null>(null);

  useEffect(() => {
    if (!localStorage.getItem('token')) { router.push('/'); return; }
    adminAPI.listEvals()
      .then((data) => { setItems(data.items); setSummary(data.summary); })
      .catch((e: any) => {
        const status = e?.response?.status;
        setError(status === 403 ? 'This page is for admins only.' : 'Could not load the evaluations. Please try again.');
      })
      .finally(() => setLoading(false));
  }, [router]);

  if (loading) return <LoadingScreen label="Loading evaluations" />;

  if (error) return <AdminLayout><p className="text-sm text-danger" role="alert">{error}</p></AdminLayout>;

  return (
    <AdminLayout>
      <p className="max-w-2xl text-sm leading-relaxed text-fg-secondary">
        An AI judge grades 1 in 10 real runs, picked at random, and every reply a user rated down.
        Look at the trend rather than a single verdict: the judge is sometimes wrong.
      </p>

      <section className="mt-10">
        <h2 className="pb-3 text-base font-semibold">Last 7 days</h2>
        {summary.length === 0 ? (
          <p className="pt-4 border-t border-line text-sm text-fg-secondary">Nothing was graded in the last 7 days.</p>
        ) : (
          <table className="admin-table">
            <thead><tr><th>Kind of run</th><th>Passed</th><th>Average score</th><th>Judged</th></tr></thead>
            <tbody>
              {summary.map(s => (
                <tr key={s.mode}>
                  <td className="font-medium">{MODE_LABEL[s.mode] ?? s.mode}s</td>
                  <td className="text-lg font-semibold">{percent(s.pass_rate)}</td>
                  <td>{percent(s.avg_score)}</td>
                  <td>{s.judged} of {s.graded}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      <section className="mt-12">
        <h2 className="pb-3 text-base font-semibold">Latest verdicts</h2>
        {items.length === 0 ? (
          <p className="pt-4 border-t border-line text-sm text-fg-secondary">Nothing has been graded yet.</p>
        ) : (
          <ul className="border-t border-line">
            {items.map(it => {
              const shown = open === it.run_id;
              return (
                <li key={it.run_id} className="border-b border-line">
                  <button type="button" className="verdict-row" aria-expanded={shown} onClick={() => setOpen(shown ? null : it.run_id)}>
                    <span className="w-24 shrink-0"><Verdict passed={it.passed} /></span>
                    <span className="flex-1 min-w-0">
                      <span className={`block text-sm text-fg ${shown ? 'whitespace-pre-wrap break-words' : 'truncate'}`}>{it.prompt}</span>
                      <span className="block mt-1 text-[13px] text-fg-secondary">{MODE_LABEL[it.mode] ?? it.mode}. {why(it)}.</span>
                    </span>
                    <span className="shrink-0 text-right">
                      <span className="block text-sm font-semibold text-fg tabular-nums">{it.score === null ? 'No score' : percent(it.score)}</span>
                      <span className="block mt-1 text-[13px] text-fg-secondary">
                        {it.graded_at && new Date(it.graded_at).toLocaleString([], { day: 'numeric', month: 'short', hour: 'numeric', minute: '2-digit' })}
                      </span>
                    </span>
                  </button>
                  {shown && <p className="sm:ml-28 pb-5 max-w-2xl text-sm leading-relaxed whitespace-pre-wrap text-fg-secondary">{it.rationale || 'The judge gave no reason.'}</p>}
                </li>
              );
            })}
          </ul>
        )}
      </section>
    </AdminLayout>
  );
}
