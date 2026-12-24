'use client';

import type { ReactNode } from 'react';
import HoldButton from './HoldButton';
import { useEscape } from '../lib/useEscape';

/** Asks before a permanent delete; the button has to be held. */
export function DeleteDialog({ title, children, onDelete, onClose }: {
  title: string;
  children: ReactNode;   // what will be lost
  onDelete: () => void;
  onClose: () => void;
}) {
  useEscape(true, onClose);
  return (
    <div className="modal-overlay" onClick={onClose}>
      <div
        role="dialog" aria-modal="true" aria-label={title}
        className="w-full max-w-md rounded-2xl overflow-hidden animate-scale-in"
        style={{ background: 'var(--bg-elevated)', border: '1px solid var(--border)', display: 'flex', flexDirection: 'column' }}
        onClick={e => e.stopPropagation()}
      >
        <div className="flex items-center justify-between px-5 py-4 border-b shrink-0" style={{ borderColor: 'var(--border)' }}>
          <span className="text-sm font-semibold text-fg truncate">{title}</span>
          <button onClick={onClose} className="btn-ghost p-2 rounded-lg" aria-label="Close" style={{ color: 'var(--text-muted)' }}>
            <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M6 18L18 6M6 6l12 12" />
            </svg>
          </button>
        </div>
        <p className="p-5 text-xs leading-relaxed text-fg">
          <span className="text-danger">This cannot be undone.</span> {children}
        </p>
        <div className="px-5 py-4 border-t flex justify-end gap-3" style={{ borderColor: 'var(--border)' }}>
          <button onClick={onClose} className="btn-ghost text-xs px-4 py-2 rounded-lg">Cancel</button>
          <HoldButton
            doneLabel="Deleting…"
            backgroundColor="var(--bg-hover)"
            fillColor="#e41823"
            textColor="var(--text-primary)"
            fillTextColor="#ffffff"
            size="sm"
            radius={10}
            fillDirection="right"
            holdTime={2500}
            releaseTime={200}
            pressScale={0.97}
            wave
            waveAmplitude={6}
            glow
            resetAfter={0}
            onHold={onDelete}
          >
            Hold to delete
          </HoldButton>
        </div>
      </div>
    </div>
  );
}
