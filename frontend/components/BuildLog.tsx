'use client';

import { useEffect, useState } from 'react';

const SHOWN_FILES = 12;   // before "Show all"

/** "1m 3s" */
export function duration(seconds: number): string {
  const whole = Math.max(0, Math.round(seconds));
  return whole < 60 ? `${whole}s` : `${Math.floor(whole / 60)}m ${whole % 60}s`;
}

/** What a run has done so far, from the agents' status lines (`report_progress` in agent/graph.py). */
export interface BuildSteps {
  phase: 'plan' | 'design' | 'write' | 'check';
  files: string[];        // in the order written; the last is being written while the phase is 'write'
  written: number;        // files up to and including the last; more than `files` holds if the page was opened midway
  total: number;
}

export const NOTHING_YET: BuildSteps = { phase: 'plan', files: [], written: 0, total: 0 };

export function nextSteps(steps: BuildSteps, line: string): BuildSteps {
  const file = line.match(/^Writing (.+) \((\d+) of (\d+)\)$/);
  if (file) {
    const files = steps.files.includes(file[1]) ? steps.files : [...steps.files, file[1]];
    return { phase: 'write', files, written: Number(file[2]), total: Number(file[3]) };
  }
  if (line.startsWith('Designing')) return { ...steps, phase: 'design' };
  if (line.startsWith('Checking')) return { ...steps, phase: 'check' };
  return steps;
}

const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? '' : 's'}`;

function Row({ state, children, note }: { state: 'done' | 'current'; children: React.ReactNode; note?: string }) {
  return (
    <li className="build-row" aria-current={state === 'current' ? 'step' : undefined}>
      <span className="build-mark" data-state={state} aria-hidden="true">
        {state === 'done' && (
          <svg className="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2.5} d="M5 13l4 4L19 7" />
          </svg>
        )}
      </span>
      <span className="flex-1 min-w-0 truncate">{children}</span>
      {note && <span className="shrink-0 text-xs text-fg-secondary">{note}</span>}
    </li>
  );
}

/** A build as it happens: a list that grows by a line for every step and every file. */
export function BuildLog({ steps, startedAt }: { steps: BuildSteps; startedAt: string | null }) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, []);
  const { phase, files, written, total } = steps;
  const unseen = written - files.length;   // written before this page was opened
  const left = total - written;

  return (
    <div role="status">
      <p className="text-sm text-fg">
        Building{startedAt && <span className="text-fg-secondary tabular-nums">, {duration((now - Date.parse(startedAt)) / 1000)} so far</span>}
      </p>
      <ol className="build-list">
        <Row state={phase === 'plan' ? 'current' : 'done'}>{phase === 'plan' ? 'Planning the app' : 'Planned the app'}</Row>
        {phase !== 'plan' && (
          <Row state={phase === 'design' ? 'current' : 'done'}>
            {phase === 'design' ? 'Deciding which files it needs' : total ? `Decided on ${plural(total, 'file')}` : 'Decided on the files'}
          </Row>
        )}
        {unseen > 0 && <Row state="done">{plural(unseen, 'file')} written</Row>}
        {files.map((path, i) => {
          const writing = phase === 'write' && i === files.length - 1;
          return <Row key={path} state={writing ? 'current' : 'done'} note={writing && left > 0 ? `${left} more after this` : undefined}><span className="font-mono text-[13px]">{path}</span></Row>;
        })}
        {phase === 'check' && <Row state="current">Checking that the files work together</Row>}
      </ol>
    </div>
  );
}

/** The same list once built: every file with its size drawn as a bar, ready to open. */
export function BuiltFiles({ files, openFile, onOpen }: { files: Record<string, string | null>; openFile: string | null; onOpen: (path: string) => void }) {
  const [all, setAll] = useState(false);
  const rows = Object.entries(files).map(([path, content]) => ({ path, lines: content?.trimEnd().split('\n').length ?? null }));
  const longest = Math.max(1, ...rows.map(row => row.lines ?? 0));
  const shown = all ? rows : rows.slice(0, SHOWN_FILES);

  return (
    <>
      <ul className="build-list">
        {shown.map(({ path, lines }) => (
          <li key={path}>
            <button type="button" onClick={() => onOpen(path)} aria-pressed={openFile === path} title={`Open ${path}`} className="build-row build-file">
              <span className="flex-1 min-w-0 sm:flex-none sm:w-2/5 truncate text-left font-mono text-[13px]">{path}</span>
              <span className="build-bar hidden sm:block" aria-hidden="true"><span style={{ width: `${((lines ?? 0) / longest) * 100}%` }} /></span>
              <span className="w-20 shrink-0 text-right text-xs text-fg-secondary tabular-nums">{lines === null ? 'not text' : plural(lines, 'line')}</span>
            </button>
          </li>
        ))}
      </ul>
      {rows.length > SHOWN_FILES && (
        <button type="button" onClick={() => setAll(a => !a)} className="mt-2 px-3 text-sm font-medium text-accent hover:underline">
          {all ? 'Show fewer' : `Show all ${rows.length} files`}
        </button>
      )}
    </>
  );
}
