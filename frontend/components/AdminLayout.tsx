'use client';

import type { ReactNode } from 'react';
import Link from 'next/link';
import { usePathname } from 'next/navigation';
import { ThemeToggle } from './ThemeToggle';

const PAGES = [
  { href: '/admin', label: 'AI quota' },
  { href: '/admin/evals', label: 'Answer quality' },
];

/** The frame of the admin pages: one column, with the header and tabs lined up with what is below them. */
export function AdminLayout({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  return (
    <div className="min-h-screen bg-canvas text-fg">
      <header className="border-b border-line">
        <div className="admin-column pt-5">
          <div className="flex items-start justify-between gap-4">
            <div>
              <Link href="/dashboard" className="btn-secondary !px-3 !py-1.5 !rounded-lg">
                <svg className="w-4 h-4 text-accent" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
                  <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M10 19l-7-7m0 0l7-7m-7 7h18" />
                </svg>
                Back to dashboard
              </Link>
              <h1 className="mt-4 text-2xl font-bold">Admin</h1>
            </div>
            <ThemeToggle />
          </div>
          <nav className="mt-5 flex gap-6" aria-label="Admin pages">
            {PAGES.map(({ href, label }) => (
              <Link key={href} href={href} aria-current={pathname === href ? 'page' : undefined} className="admin-tab">{label}</Link>
            ))}
          </nav>
        </div>
      </header>
      <main className="admin-column py-8">{children}</main>
    </div>
  );
}
