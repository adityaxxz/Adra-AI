'use client';

import { useEffect, useRef, useState, type KeyboardEvent, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { useEscape } from '../lib/useEscape';

export interface RowMenuItem {
  label: string;
  icon: ReactNode;
  onSelect: () => void;
  danger?: boolean;
}

const ITEM_HEIGHT = 36;

/** The three dots at the end of a sidebar row, and the menu they open. */
export function RowMenu({ label, items }: { label: string; items: RowMenuItem[] }) {
  const [at, setAt] = useState<{ top: number; left: number } | null>(null);   // null: closed
  const buttonRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const open = at !== null;
  useEscape(open, () => { setAt(null); buttonRef.current?.focus(); });

  const toggle = () => {
    if (open) { setAt(null); return; }
    const button = buttonRef.current!.getBoundingClientRect();
    const height = items.length * ITEM_HEIGHT + 10;
    const below = button.bottom + 4;
    setAt({ top: below + height > window.innerHeight ? button.top - 4 - height : below, left: Math.min(button.left, window.innerWidth - 184) });
  };

  useEffect(() => {
    if (!open) return;
    menuRef.current?.querySelector('button')?.focus();
    const close = () => setAt(null);
    const onDown = (e: MouseEvent) => {
      const target = e.target as Node;
      if (!menuRef.current?.contains(target) && !buttonRef.current?.contains(target)) close();
    };
    document.addEventListener('mousedown', onDown);
    window.addEventListener('scroll', close, true);   // it would stay behind while its row moves away
    window.addEventListener('resize', close);
    return () => {
      document.removeEventListener('mousedown', onDown);
      window.removeEventListener('scroll', close, true);
      window.removeEventListener('resize', close);
    };
  }, [open]);

  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    if (e.key === 'Tab') setAt(null);
    if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return;
    e.preventDefault();
    const buttons = [...e.currentTarget.querySelectorAll('button')];
    const step = e.key === 'ArrowDown' ? 1 : -1;
    buttons[(buttons.indexOf(document.activeElement as HTMLButtonElement) + step + buttons.length) % buttons.length].focus();
  };

  return (
    <>
      <button
        ref={buttonRef} type="button" onClick={toggle} className="row-menu-button"
        aria-label={label} aria-haspopup="menu" aria-expanded={open}
      >
        <svg className="w-4 h-4" fill="currentColor" viewBox="0 0 24 24" aria-hidden="true">
          <circle cx="5" cy="12" r="1.75" /><circle cx="12" cy="12" r="1.75" /><circle cx="19" cy="12" r="1.75" />
        </svg>
      </button>
      {/* In the body: the sidebar scrolls and would cut it off */}
      {at && createPortal(
        <div ref={menuRef} role="menu" aria-label={label} className="row-menu" style={at} onKeyDown={onKeyDown}>
          {items.map(({ label: text, icon, onSelect, danger }) => (
            <button
              key={text} type="button" role="menuitem" onClick={() => { setAt(null); onSelect(); }}
              className={`profile-menu-item ${danger ? '!text-danger' : ''}`} style={{ height: ITEM_HEIGHT }}
            >
              {icon}{text}
            </button>
          ))}
        </div>, document.body)}
    </>
  );
}
