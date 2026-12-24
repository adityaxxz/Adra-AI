'use client';

import { useEffect, type RefObject } from 'react';

export type Mode = 'ask' | 'editor';

/** The message box: Ask or Edit, the text, and send. Enter sends, Shift+Enter starts a new line. */
export function ChatInput({ inputRef, value, onChange, mode, onMode, onSend, placeholder, disabled, busy = false }: {
  inputRef: RefObject<HTMLTextAreaElement | null>;
  value: string;
  onChange: (value: string) => void;
  mode: Mode;
  onMode?: (mode: Mode) => void;   // without it there is no Ask/Edit switch
  onSend: () => void;
  placeholder: string;
  disabled: boolean;
  busy?: boolean;                  // a message is being answered
}) {
  // As tall as its text, up to a limit
  useEffect(() => {
    const el = inputRef.current;
    if (!el) return;
    el.style.height = 'auto';
    el.style.height = `${Math.min(el.scrollHeight, 160)}px`;
  }, [value, inputRef]);

  const canSend = !disabled && !!value.trim();

  return (
    <form
      onSubmit={e => { e.preventDefault(); if (canSend) onSend(); }}
      className="chat-column flex items-center gap-2 sm:gap-3 rounded-2xl px-2.5 sm:px-4 py-2.5 sm:py-3 transition-all"
      title="Enter to send, Shift+Enter for a new line"
      style={{ background: 'var(--bg-elevated)', border: `1px solid ${busy ? 'var(--border-hover)' : 'var(--border)'}` }}
    >
      {onMode && (
        <div className="flex rounded-xl p-0.5 gap-0.5 shrink-0" style={{ background: 'var(--bg-hover)', border: '1px solid var(--border)' }}>
          {(['ask', 'editor'] as Mode[]).map(m => (
            <button
              key={m} type="button" onClick={() => onMode(m)} id={`mode-${m}`} aria-pressed={mode === m}
              className="px-3 py-1.5 rounded-lg text-xs font-semibold transition-all"
              style={{ background: mode === m ? 'var(--accent-solid)' : 'transparent', color: mode === m ? 'var(--on-accent)' : 'var(--text-muted)' }}
            >
              {m === 'ask' ? 'Ask' : 'Edit'}
            </button>
          ))}
        </div>
      )}
      <textarea
        ref={inputRef}
        value={value}
        onChange={e => onChange(e.target.value)}
        onKeyDown={e => {
          if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); if (canSend) onSend(); }
        }}
        placeholder={placeholder}
        aria-label="Message"
        rows={1}
        disabled={disabled}
        className="flex-1 min-w-0 bg-transparent text-sm outline-none resize-none py-0.5 leading-relaxed text-fg"
        style={{ maxHeight: 160, minHeight: '1.5rem' }}
        id="chat-input"
      />
      <button
        type="submit" disabled={!canSend} aria-label="Send" id="send-btn"
        className="shrink-0 w-9 h-9 rounded-xl flex items-center justify-center transition-all"
        style={{ background: canSend ? 'var(--accent-solid)' : 'var(--bg-active)', color: canSend ? 'var(--on-accent)' : 'var(--text-muted)' }}
      >
        <svg className={`w-5 h-5 ${busy ? 'animate-spin' : ''}`} fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
          <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2}
            d={busy
              ? 'M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15'
              : 'M12 19l9 2-9-18-9 18 9-2zm0 0v-8'} />
        </svg>
      </button>
    </form>
  );
}
