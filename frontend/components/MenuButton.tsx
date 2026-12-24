'use client';

import { setSidebarOpen } from '../lib/sidebarDrawer';

/** Opens the sidebar on a narrow screen; not shown on a wide one, where the sidebar is always there. */
export function MenuButton({ className = '' }: { className?: string }) {
  return (
    <button type="button" onClick={() => setSidebarOpen(true)} aria-label="Open the menu" className={`menu-button ${className}`}>
      <svg className="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
        <path strokeLinecap="round" strokeWidth={2} d="M4 7h16M4 12h16M4 17h10" />
      </svg>
    </button>
  );
}
