'use client';

import { useState } from 'react';
import { UserAvatar } from './ChatMessage';
import { useEscape } from '../lib/useEscape';

const MAX_PROMPT_CHARS = 8000;   // the backend's limit (backend/guardrails.py)
const LONG = 700;                // characters; a longer prompt is folded

/** What the project was built from, as the user's first message. `onRebuild` is given only while it can be edited. */
export function ProjectPrompt({ prompt, userName, fileCount, hasChatCopy, onRebuild, onDownload }: {
  prompt: string;
  userName?: string;
  fileCount: number;
  hasChatCopy: boolean;
  onRebuild?: (prompt: string) => Promise<boolean>;   // whether the build started
  onDownload: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [draft, setDraft] = useState<string | null>(null);   // null: not being edited
  const [confirming, setConfirming] = useState(false);
  useEscape(confirming, () => setConfirming(false));

  const editing = draft !== null && !!onRebuild;
  const changed = !!draft?.trim() && draft.trim() !== prompt.trim();
  const long = prompt.length > LONG;

  const rebuild = async () => {
    setConfirming(false);
    if (await onRebuild!(draft!.trim())) setDraft(null);   // refused: what they typed is still there
  };

  return (
    <div className="flex flex-row-reverse gap-3">
      <UserAvatar name={userName} />
      {editing ? (
        <form
          className="flex-1 min-w-0" onSubmit={e => { e.preventDefault(); if (changed) (fileCount ? setConfirming(true) : rebuild()); }}
        >
          <textarea
            autoFocus value={draft!} onChange={e => setDraft(e.target.value)} maxLength={MAX_PROMPT_CHARS} rows={5} aria-label="Prompt"
            onFocus={e => e.target.setSelectionRange(e.target.value.length, e.target.value.length)}
            className="input-field resize-y leading-relaxed"
          />
          <div className="mt-2 flex justify-end gap-2">
            <button type="button" onClick={() => setDraft(null)} className="btn-ghost">Cancel</button>
            <button type="submit" disabled={!changed} className="btn-primary !px-4 !py-2">Rebuild</button>
          </div>
        </form>
      ) : (
        <div className="min-w-0 max-w-[88%] sm:max-w-[80%] flex flex-col items-end gap-1.5">
          <p className="chat-bubble-user whitespace-pre-wrap break-words">
            {long && !open ? `${prompt.slice(0, LONG).trimEnd()}…` : prompt}
          </p>
          <div className="flex gap-4 px-1 text-xs font-medium text-fg-secondary">
            {long && <button type="button" onClick={() => setOpen(o => !o)} className="hover:text-accent">{open ? 'Show less' : 'Show all'}</button>}
            {onRebuild && <button type="button" onClick={() => setDraft(prompt)} className="hover:text-accent">Edit and rebuild</button>}
          </div>
        </div>
      )}

      {confirming && (
        <div className="modal-overlay" onClick={() => setConfirming(false)}>
          <div role="dialog" aria-modal="true" aria-label="Rebuild this project" className="modal-content !max-w-md !p-6 animate-scale-in" onClick={e => e.stopPropagation()}>
            <h2 className="text-lg font-bold text-fg">Rebuild this project?</h2>
            <p className="mt-2 text-sm leading-relaxed text-fg-secondary">
              {fileCount === 1 ? 'The file here will be replaced' : `All ${fileCount} files here will be replaced`}, and you can’t undo it.
              Download them first if you want to keep them.
              {hasChatCopy && ' Your chat about this project keeps its own copy of the files.'}
            </p>
            <div className="mt-6 flex items-center gap-2">
              <button type="button" onClick={onDownload} className="btn-ghost !-ml-3 mr-auto">Download files</button>
              <button type="button" onClick={() => setConfirming(false)} className="btn-secondary !px-4 !py-2">Cancel</button>
              <button type="button" onClick={rebuild} className="btn-primary !px-4 !py-2">Rebuild</button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
