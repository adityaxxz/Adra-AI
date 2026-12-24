'use client';

import { useMemo, useRef, useState } from 'react';
import dynamic from 'next/dynamic';
import { userErrorMessage } from '../lib/apiError';
import { languageOf } from '../lib/fileLanguage';
import { defineEditorThemes, editorTheme } from '../lib/editorTheme';
import { useTheme } from '../lib/theme';

// Monaco is large; load it only when a diff is first opened, and never on the server.
const DiffEditor = dynamic(() => import('@monaco-editor/react').then(m => m.DiffEditor), {
  ssr: false,
  loading: () => null,   // FileDiff shows a placeholder
});

type Status = 'pending' | 'accepted' | 'rejected';

export interface ResolveDecision {
  accept: string[];
  reject: string[];
  edited: Record<string, string>;
}

interface Props {
  editedFiles: Record<string, string>;
  /** Pre-edit content per file; null = the run created it. A file missing here can't be rejected. */
  originalFiles: Record<string, string | null>;
  review?: Record<string, Status>;
  /** Resolves with the paths the server refused to touch (changed since this run). Rejects on failure. */
  onResolve: (decision: ResolveDecision) => Promise<string[]>;
}

/** Added/removed line counts via LCS, or null when the file is too big to be worth diffing here. */
function lineChanges(before: string | null, after: string): { added: number; removed: number } | null {
  const b = after === '' ? [] : after.split('\n');
  if (before === null) return { added: b.length, removed: 0 };
  const a = before === '' ? [] : before.split('\n');
  if (a.length * b.length > 4_000_000) return null;
  let prev: number[] = new Array(b.length + 1).fill(0);
  for (let i = 1; i <= a.length; i++) {
    const cur: number[] = new Array(b.length + 1).fill(0);
    for (let j = 1; j <= b.length; j++) {
      cur[j] = a[i - 1] === b[j - 1] ? prev[j - 1] + 1 : Math.max(prev[j], cur[j - 1]);
    }
    prev = cur;
  }
  return { added: b.length - prev[b.length], removed: a.length - prev[b.length] };
}

const LINE_HEIGHT = 18;
const FOLD_HEIGHT = 24;        // a "N hidden lines" bar
const CONTEXT_LINES = 4;
const REVEAL_ANYWAY_MS = 4000;

/** One file's diff. Monaco first draws the whole file and folds the unchanged lines only once it has compared the two
 *  versions, so it stays behind a placeholder of about the final height until then. */
function FileDiff({ path, original, modified, changes, readOnly, onMount }: {
  path: string; original: string; modified: string; changes: ReturnType<typeof lineChanges>; readOnly: boolean;
  onMount: (editor: any) => void;
}) {
  const theme = useTheme();
  const [ready, setReady] = useState(false);
  const [height, setHeight] = useState(() => {
    const all = Math.max(original.split('\n').length, modified.split('\n').length);
    const shown = changes ? Math.min(changes.added + changes.removed + 2 * CONTEXT_LINES, all + changes.removed) : all;
    return Math.min(Math.max(shown * LINE_HEIGHT + 2 * FOLD_HEIGHT, 60), 480);
  });

  const mounted = (editor: any) => {
    onMount(editor);
    const pane = editor.getModifiedEditor();
    const fit = () => setHeight(Math.min(Math.max(pane.getContentHeight() + 4, 60), 480));
    let revealed = false;
    const reveal = () => {
      if (revealed) return;
      revealed = true;
      // Two frames: the folding is applied just after the comparison is announced
      requestAnimationFrame(() => requestAnimationFrame(() => {
        if (!editor.getModel()) return;   // closed meanwhile
        fit();
        pane.onDidContentSizeChange(fit);
        setReady(true);
      }));
    };
    editor.onDidUpdateDiff(reveal);
    if (editor.getLineChanges()) reveal();
    setTimeout(reveal, REVEAL_ANYWAY_MS);
  };

  return (
    <div className="relative" style={{ height }}>
      {!ready && <div className="absolute inset-0 p-3" role="status" aria-label="Loading the changes"><div className="skeleton h-full" /></div>}
      <div style={{ visibility: ready ? 'visible' : 'hidden' }}>
        <DiffEditor
          height={height}
          loading={null}
          language={languageOf(path)}
          theme={editorTheme(theme)} beforeMount={defineEditorThemes}
          original={original}
          modified={modified}
          onMount={mounted}
          options={{
            // Show only what changed, with a few lines of context; the rest folds into "Show N hidden lines".
            hideUnchangedRegions: { enabled: true, contextLineCount: CONTEXT_LINES, minimumLineCount: 3, revealLineCount: 20 },
            // Inline only: in a chat-width card Monaco falls back to inline anyway.
            renderSideBySide: false,
            originalEditable: false,
            readOnly,
            minimap: { enabled: false },
            scrollBeyondLastLine: false,
            fontSize: 12,
            renderOverviewRuler: false,
            automaticLayout: true,
          }}
        />
      </div>
    </div>
  );
}

function ActionButton({ label, color, disabled, onClick }: {
  label: string; color: string; disabled?: boolean; onClick: () => void;
}) {
  return (
    <button
      type="button"
      disabled={disabled}
      onClick={onClick}
      className="px-2.5 py-1 rounded-md font-medium transition-opacity disabled:opacity-40"
      style={{ color, border: `1px solid ${color}55`, background: `${color}14` }}
    >
      {label}
    </button>
  );
}

export function EditedFilesReview({ editedFiles, originalFiles, review, onResolve }: Props) {
  const paths = Object.keys(editedFiles);
  const [open, setOpen] = useState<Set<string>>(() => new Set(paths.length === 1 ? paths : []));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [skipped, setSkipped] = useState<string[]>([]);
  // Live Monaco editors (to read hand edits), and edits kept across collapse, which unmounts the editor.
  const editors = useRef<Record<string, any>>({});
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  // Content height once Monaco has collapsed the unchanged regions (it changes as regions are expanded).

  const statusOf = (p: string): Status => review?.[p] ?? 'pending';
  const pending = paths.filter(p => statusOf(p) === 'pending');
  const counts = useMemo(
    () => Object.fromEntries(paths.map(p => [p, lineChanges(originalFiles[p] ?? null, editedFiles[p] ?? '')])),
    [editedFiles, originalFiles] // eslint-disable-line react-hooks/exhaustive-deps
  );

  const currentContent = (p: string): string => {
    const live = editors.current[p]?.getModifiedEditor?.().getValue();
    return live ?? drafts[p] ?? editedFiles[p] ?? '';
  };

  const toggle = (p: string) => {
    if (open.has(p)) {
      const live = editors.current[p]?.getModifiedEditor?.().getValue();
      if (live !== undefined) setDrafts(d => ({ ...d, [p]: live }));
      delete editors.current[p];   // the editor unmounts; its draft is what counts now
    }
    setOpen(prev => {
      const next = new Set(prev);
      next.has(p) ? next.delete(p) : next.add(p);
      return next;
    });
  };

  const resolve = async (accept: string[], reject: string[]) => {
    setBusy(true);
    setError(null);
    try {
      const edited: Record<string, string> = {};
      for (const p of accept) {
        const content = currentContent(p);
        if (content !== editedFiles[p]) edited[p] = content;
      }
      setSkipped(await onResolve({ accept, reject, edited }));
    } catch (e) {
      setError(userErrorMessage(e, "Couldn't save that decision. Try again."));
    } finally {
      setBusy(false);
    }
  };

  const canReject = (p: string) => p in originalFiles;

  return (
    <div
      className="rounded-xl overflow-hidden text-xs"
      style={{ background: 'var(--accent-light)', border: '1px solid var(--border-hover)', width: '100%' }}
    >
      <div
        className="flex items-center gap-2 px-4 py-2.5"
        style={{ borderBottom: '1px solid var(--accent-light)', background: 'var(--accent-light)' }}
      >
        <span className="font-semibold" style={{ color: 'var(--accent)' }}>
          Edited {paths.length} file{paths.length !== 1 ? 's' : ''}
        </span>
        <span style={{ color: 'var(--text-muted)' }}>
          {pending.length > 0 ? `${pending.length} to review` : 'all reviewed'}
        </span>
        <div className="ml-auto flex items-center gap-1.5">
          {pending.length > 1 && (
            <>
              <ActionButton label="Reject all" color="var(--danger)" disabled={busy}
                onClick={() => resolve([], pending.filter(canReject))} />
              <ActionButton label="Accept all" color="var(--success)" disabled={busy}
                onClick={() => resolve(pending, [])} />
            </>
          )}
        </div>
      </div>

      {(error || skipped.length > 0) && (
        <div className="px-4 py-2" role="alert" style={{ color: 'var(--warning)', background: 'var(--warning-bg)' }}>
          {error ?? `Left as is because a later change touched them: ${skipped.join(', ')}`}
        </div>
      )}

      <div className="p-3 space-y-2">
        {paths.map(p => {
          const status = statusOf(p);
          const isOpen = open.has(p);
          const c = counts[p];
          const original = originalFiles[p] ?? '';
          return (
            <div key={p} className="rounded-lg overflow-hidden"
              style={{ background: 'var(--bg-base)', border: '1px solid var(--border)' }}>
              <div className="flex items-center gap-2 px-3 py-2"
                style={{ background: 'var(--bg-hover)', borderBottom: isOpen ? '1px solid var(--border)' : 'none' }}>
                <button type="button" onClick={() => toggle(p)} className="flex items-center gap-2 min-w-0 flex-1 text-left"
                  aria-expanded={isOpen}>
                  <span style={{ color: 'var(--text-muted)' }}>{isOpen ? '▾' : '▸'}</span>
                  <span className="font-mono font-semibold truncate" style={{ color: 'var(--accent)' }}>{p}</span>
                  {originalFiles[p] === null && (
                    <span className="px-1.5 rounded" style={{ color: 'var(--success)', background: 'var(--success-bg)' }}>new</span>
                  )}
                  {c && (
                    <span className="font-mono shrink-0">
                      <span style={{ color: 'var(--success)' }}>+{c.added}</span>{' '}
                      <span style={{ color: 'var(--danger)' }}>−{c.removed}</span>
                    </span>
                  )}
                </button>
                {status === 'pending' ? (
                  <div className="flex items-center gap-1.5 shrink-0">
                    {canReject(p) && (
                      <ActionButton label="Reject" color="var(--danger)" disabled={busy} onClick={() => resolve([], [p])} />
                    )}
                    <ActionButton label="Accept" color="var(--success)" disabled={busy} onClick={() => resolve([p], [])} />
                  </div>
                ) : (
                  <span className="shrink-0 font-medium"
                    style={{ color: status === 'accepted' ? 'var(--success)' : 'var(--danger)' }}>
                    {status === 'accepted' ? '✓ Accepted' : '✕ Rejected'}
                  </span>
                )}
              </div>
              {isOpen && (
                <FileDiff
                  path={p}
                  original={original}
                  modified={drafts[p] ?? editedFiles[p] ?? ''}
                  changes={c}
                  readOnly={status !== 'pending'}   // hand-edit only while undecided
                  onMount={editor => { editors.current[p] = editor; }}
                />
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}
