'use client';

import { memo, useMemo, useState } from 'react';
import { ChatMessage as ChatMessageType } from '../lib/chatStorage';
import { EditedFilesReview, ResolveDecision } from './EditedFilesReview';
import { renderMarkdown } from '../lib/markdown';
import { toast } from '../lib/toast';

interface ChatMessageProps {
  message: ChatMessageType;
  /** Finds the repository file a name in the reply refers to; those names open it. */
  fileOf?: (text: string) => string | null;
  onOpenFile?: (filePath: string) => void;
  /** Accept/reject this reply's edits. Resolves with the paths left untouched because they changed since. */
  onResolveEdits?: (decision: ResolveDecision) => Promise<string[]>;
  animate?: boolean;
  userName?: string;
  /** Rate this reply. Rejects if it could not be saved. Thumbs only show when this and message.runSessionId exist. */
  onRate?: (rating: 'up' | 'down') => Promise<void>;
  onRetry?: () => void;   // shown on a failed run's reply; resends the same request
  onRunAsEdit?: () => void;   // shown when a change was asked for in Ask mode
}

export function UserAvatar({ name }: { name?: string }) {
  return (
    <div
      className="w-7 h-7 rounded-full shrink-0 hidden sm:flex items-center justify-center text-xs font-semibold"
      style={{ background: 'var(--accent-light)', color: 'var(--text-accent)', border: '1px solid var(--border-hover)' }}
    >
      {name?.[0]?.toUpperCase() || 'U'}
    </div>
  );
}

export function AIAvatar() {
  return (
    <img
      src="/logo.png"
      alt="Adra-AI"
      className="w-7 h-7 rounded-lg shrink-0 object-contain hidden sm:block"
    />
  );
}

function RatingButtons({ rating, onRate }: { rating?: 'up' | 'down'; onRate: (r: 'up' | 'down') => Promise<void> }) {
  const [pending, setPending] = useState(false);
  const [failed, setFailed] = useState(false);

  const rate = async (value: 'up' | 'down') => {
    if (pending || value === rating) return;
    setPending(true);
    setFailed(false);
    try {
      await onRate(value);
    } catch {
      setFailed(true);
    } finally {
      setPending(false);
    }
  };

  const button = (value: 'up' | 'down', label: string, path: string) => {
    const active = rating === value;
    return (
      <button
        type="button"
        aria-label={label}
        aria-pressed={active}
        title={label}
        disabled={pending}
        onClick={() => rate(value)}
        className="p-1 rounded-md transition-colors disabled:opacity-50"
        style={{ color: active ? 'var(--accent)' : 'var(--text-muted)', background: active ? 'var(--accent-light)' : 'transparent' }}
      >
        <svg className="w-3.5 h-3.5" fill={active ? 'currentColor' : 'none'} stroke="currentColor" viewBox="0 0 24 24">
          <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d={path} />
        </svg>
      </button>
    );
  };

  return (
    <div className="flex items-center gap-1">
      {button('up', 'Good response', 'M14 9V5a3 3 0 00-3-3l-4 9v11h11.28a2 2 0 002-1.7l1.38-9a2 2 0 00-2-2.3H14zM7 22H4a2 2 0 01-2-2v-7a2 2 0 012-2h3')}
      {button('down', 'Bad response', 'M10 15v4a3 3 0 003 3l4-9V2H5.72a2 2 0 00-2 1.7l-1.38 9a2 2 0 002 2.3H10zM17 2h2.67A2.31 2.31 0 0122 4v7a2.31 2.31 0 01-2.33 2H17')}
      {failed && (
        <span className="text-[10px]" role="alert" style={{ color: 'var(--danger)' }}>
          Couldn't save your rating
        </span>
      )}
    </div>
  );
}

export function ChatMessage({ message, fileOf, onOpenFile, onResolveEdits, animate = true, userName, onRate, onRetry, onRunAsEdit }: ChatMessageProps) {
  const isUser = message.role === 'user';
  const [copied, setCopied] = useState(false);
  const hasEditedFiles = message.editedFiles && Object.keys(message.editedFiles).length > 0;

  return (
    <div
      className={`flex gap-3 ${isUser ? 'flex-row-reverse' : 'flex-row'} ${animate ? 'animate-fade-in-up' : ''}`}
    >
      {isUser ? <UserAvatar name={userName} /> : <AIAvatar />}

      <div className={`flex flex-col gap-2 min-w-0 ${isUser ? 'items-end max-w-[88%] sm:max-w-[80%]' : 'items-start flex-1 pt-0.5'}`}>
        {/* Message bubble */}
        {isUser ? (
          <div className="chat-bubble-user">
            <p className="text-sm leading-relaxed whitespace-pre-wrap">{message.content}</p>
          </div>
        ) : (
          <Reply content={message.content} fileOf={fileOf} onOpenFile={onOpenFile} />
        )}

        {/* Edited files: diff review when the run recorded the originals */}
        {!isUser && hasEditedFiles && message.originalFiles && onResolveEdits && (
          <EditedFilesReview
            editedFiles={message.editedFiles!}
            originalFiles={message.originalFiles}
            review={message.editReview}
            onResolve={onResolveEdits}
          />
        )}

        {/* Edited files card (older replies saved without originals) */}
        {!isUser && hasEditedFiles && !(message.originalFiles && onResolveEdits) && (
          <div
            className="rounded-xl overflow-hidden text-xs"
            style={{
              background: 'var(--accent-light)',
              border: '1px solid var(--border-hover)',
              maxWidth: '100%',
            }}
          >
            <div
              className="flex items-center gap-2 px-4 py-2.5"
              style={{ borderBottom: '1px solid var(--accent-light)', background: 'var(--accent-light)' }}
            >
              <svg className="w-3.5 h-3.5" style={{ color: 'var(--accent)' }} fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2}
                  d="M11 5H6a2 2 0 00-2 2v11a2 2 0 002 2h11a2 2 0 002-2v-5m-1.414-9.414a2 2 0 112.828 2.828L11.828 15H9v-2.828l8.586-8.586z" />
              </svg>
              <span className="font-semibold" style={{ color: 'var(--accent)' }}>
                Edited {Object.keys(message.editedFiles!).length} file{Object.keys(message.editedFiles!).length !== 1 ? 's' : ''}
              </span>
            </div>
            <div className="p-3 space-y-2">
              {Object.entries(message.editedFiles!).map(([filePath, content]) => (
                <div
                  key={filePath}
                  className="rounded-lg overflow-hidden"
                  style={{ background: 'var(--bg-base)', border: '1px solid var(--border)' }}
                >
                  <div
                    className="flex items-center justify-between px-3 py-2"
                    style={{ borderBottom: '1px solid var(--border)', background: 'var(--bg-hover)' }}
                  >
                    <span className="font-mono font-semibold truncate" style={{ color: 'var(--accent)', maxWidth: '70%' }}>
                      {filePath}
                    </span>
                    {onOpenFile && (
                      <button
                        onClick={() => onOpenFile(filePath)}
                        className="shrink-0 hover:text-accent transition-colors ml-2"
                        style={{ color: 'var(--text-muted)' }}
                      >
                        Open ↗
                      </button>
                    )}
                  </div>
                  <pre className="p-3 text-xs leading-relaxed overflow-auto max-h-48 whitespace-pre-wrap" style={{ color: 'var(--text-primary)' }}>
                    {content || '(empty)'}
                  </pre>
                </div>
              ))}
            </div>
          </div>
        )}

        {!isUser && message.suggestEdit && onRunAsEdit && (
          <button onClick={onRunAsEdit} className="btn-primary text-sm" id="run-as-edit-btn">Run in Edit mode</button>
        )}

        {/* Timestamp + rating */}
        <div className={`flex items-center gap-2 ${isUser ? 'px-1' : ''}`}>
          {message.timestamp && (
            <span className="text-[10px]" style={{ color: 'var(--text-muted)' }}>
              {new Date(message.timestamp).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}
            </span>
          )}
          {!isUser && (
            <button
              type="button" className="p-1 rounded-md text-fg-muted hover:text-fg transition-colors"
              title={copied ? 'Copied' : 'Copy reply'} aria-label={copied ? 'Copied' : 'Copy reply'}
              onClick={async () => {
                if (!await copyText(message.content)) return;
                setCopied(true);
                setTimeout(() => setCopied(false), 2000);
              }}
            >
              <svg className="w-3.5 h-3.5" fill="none" stroke="currentColor" strokeWidth={2} viewBox="0 0 24 24">
                {copied
                  ? <path strokeLinecap="round" strokeLinejoin="round" d="M5 13l4 4L19 7" />
                  : <><rect x="9" y="9" width="13" height="13" rx="2" /><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" /></>}
              </svg>
            </button>
          )}
          {!isUser && message.runSessionId && onRate && <RatingButtons rating={message.rating} onRate={onRate} />}
          {!isUser && message.retry && onRetry && (
            <button
              onClick={onRetry}
              className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[11px] font-semibold border transition-all duration-200 bg-accent-soft border-[var(--border-hover)] hover:border-accent text-accent"
              id="retry-btn"
            >
              <svg className="w-3 h-3" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2}
                  d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15" />
              </svg>
              Try again
            </button>
          )}
        </div>
      </div>
    </div>
  );
}

async function copyText(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    toast('Could not copy. Please try again.');
    return false;
  }
}

/** A reply's text. Memoised: re-setting its HTML would undo the "Copied" labels and any text selection. */
const Reply = memo(function Reply({ content, fileOf, onOpenFile }: Pick<ChatMessageProps, 'fileOf' | 'onOpenFile'> & { content: string }) {
  const html = useMemo(() => renderMarkdown(content, fileOf), [content, fileOf]);

  // The HTML is plain markup, so its buttons are handled here
  const activate = async (target: HTMLElement) => {
    const file = target.closest<HTMLElement>('.file-link')?.dataset.file;
    if (file) { onOpenFile?.(file); return; }
    const button = target.closest<HTMLElement>('.chat-copy');
    const code = button?.closest('.chat-code-block')?.querySelector('pre')?.textContent;
    if (button && code != null && await copyText(code)) {
      button.textContent = 'Copied';
      setTimeout(() => { button.textContent = 'Copy'; }, 2000);
    }
  };

  return (
    <div
      className="prose-chat"
      onClick={e => activate(e.target as HTMLElement)}
      onKeyDown={e => {
        if (e.key === 'Enter' && (e.target as HTMLElement).classList.contains('file-link')) activate(e.target as HTMLElement);
      }}
      dangerouslySetInnerHTML={{ __html: html }}
    />
  );
});

/** "Thinking..." until the run reports what it is doing ("Planning the changes", "Writing app.js (1 of 2)"). */
export function TypingIndicator({ label = 'Thinking' }: { label?: string }) {
  return (
    <div className="flex gap-3 animate-fade-in">
      <AIAvatar />
      <div className="flex items-center gap-2 pt-1 text-sm">
        <span style={{ color: 'var(--text-secondary)' }}>{label}</span>
        <div className="flex items-center gap-1">
          <span className="typing-dot" />
          <span className="typing-dot" />
          <span className="typing-dot" />
        </div>
      </div>
    </div>
  );
}
