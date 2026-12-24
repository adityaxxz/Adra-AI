'use client';

import { useEffect, useState, useCallback } from 'react';
import Link from 'next/link';
import { useRouter, usePathname } from 'next/navigation';
import { toast } from '../lib/toast';
import { listChats, deleteChat, renameChat, onChatsChanged, type ChatSummary } from '../lib/chatStorage';

interface Project {
  id: string;
  name: string;
  status: string;
}

interface Repository {
  id: string;
  name: string;
  is_indexed: boolean;
  provider: string;
  created_at?: string;
}

interface SidebarProps {
  projects?: Project[];
  repositories?: Repository[];
  onNewChat?: () => void;
  activeRepoId?: string;
  activeSessionId?: string;
  onSelectSession?: (sessionId: string) => void;
  className?: string;
}

function useUser() {
  const [user, setUser] = useState<any>(null);
  useEffect(() => {
    try {
      const u = localStorage.getItem('user');
      if (u) setUser(JSON.parse(u));
    } catch {}
  }, []);
  return user;
}

function ChevronIcon({ open }: { open: boolean }) {
  return (
    <svg
      className={`w-3.5 h-3.5 transition-transform duration-200 ${open ? 'rotate-90' : ''}`}
      fill="none" stroke="currentColor" viewBox="0 0 24 24"
    >
      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M9 5l7 7-7 7" />
    </svg>
  );
}

function DashboardIcon() {
  return (
    <svg className="w-4 h-4 shrink-0" fill="none" stroke="currentColor" viewBox="0 0 24 24">
      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2}
        d="M4 6a2 2 0 012-2h2a2 2 0 012 2v2a2 2 0 01-2 2H6a2 2 0 01-2-2V6zM14 6a2 2 0 012-2h2a2 2 0 012 2v2a2 2 0 01-2 2h-2a2 2 0 01-2-2V6zM4 16a2 2 0 012-2h2a2 2 0 012 2v2a2 2 0 01-2 2H6a2 2 0 01-2-2v-2zM14 16a2 2 0 012-2h2a2 2 0 012 2v2a2 2 0 01-2 2h-2a2 2 0 01-2-2v-2z" />
    </svg>
  );
}

function FolderIcon({ className = 'w-4 h-4' }) {
  return (
    <svg className={`${className} shrink-0`} fill="none" stroke="currentColor" viewBox="0 0 24 24">
      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2}
        d="M3 7v10a2 2 0 002 2h14a2 2 0 002-2V9a2 2 0 00-2-2h-6l-2-2H5a2 2 0 00-2 2z" />
    </svg>
  );
}

function RepoIcon({ className = 'w-4 h-4' }) {
  return (
    <svg className={`${className} shrink-0`} fill="none" stroke="currentColor" viewBox="0 0 24 24">
      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2}
        d="M7 16a4 4 0 01-.88-7.903A5 5 0 1115.9 6L16 6a5 5 0 011 9.9M15 13l-3-3m0 0l-3 3m3-3v12" />
    </svg>
  );
}

function ChatIcon({ className = 'w-3.5 h-3.5' }) {
  return (
    <svg className={`${className} shrink-0`} fill="none" stroke="currentColor" viewBox="0 0 24 24">
      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2}
        d="M8 12h.01M12 12h.01M16 12h.01M21 12c0 4.418-4.03 8-9 8a9.863 9.863 0 01-4.255-.949L3 20l1.395-3.72C3.512 15.042 3 13.574 3 12c0-4.418 4.03-8 9-8s9 3.582 9 8z" />
    </svg>
  );
}

function PlusIcon() {
  return (
    <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M12 4v16m8-8H4" />
    </svg>
  );
}

function TrashIcon() {
  return (
    <svg className="w-3 h-3" fill="none" stroke="currentColor" viewBox="0 0 24 24">
      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2}
        d="M19 7l-.867 12.142A2 2 0 0116.138 21H7.862a2 2 0 01-1.995-1.858L5 7m5 4v6m4-6v6m1-10V4a1 1 0 00-1-1h-4a1 1 0 00-1 1v3M4 7h16" />
    </svg>
  );
}

function PencilIcon() {
  return (
    <svg className="w-3 h-3" fill="none" stroke="currentColor" viewBox="0 0 24 24">
      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2}
        d="M15.232 5.232l3.536 3.536M9 13l6.586-6.586a2 2 0 112.828 2.828L11.828 15.828 8 16.5l1-3.5zM19 20H5" />
    </svg>
  );
}

function LogoutIcon() {
  return (
    <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2}
        d="M17 16l4-4m0 0l-4-4m4 4H7m6 4v1a3 3 0 01-3 3H6a3 3 0 01-3-3V7a3 3 0 013-3h4a3 3 0 013 3v1" />
    </svg>
  );
}

// Which sidebar dropdowns the user left open, so they survive a reload and moving between pages
// (every page mounts its own Sidebar). Only the user's own clicks are saved.
const SIDEBAR_STATE_KEY = 'adra_sidebar_state';
type SidebarState = { projects?: boolean; repos?: boolean; repoChats?: Record<string, boolean> };

function readSidebarState(): SidebarState {
  try {
    return JSON.parse(localStorage.getItem(SIDEBAR_STATE_KEY) || '{}');
  } catch {
    return {};
  }
}

function saveSidebarState(update: (s: SidebarState) => SidebarState) {
  try {
    localStorage.setItem(SIDEBAR_STATE_KEY, JSON.stringify(update(readSidebarState())));
  } catch {
    // storage full or blocked: the dropdowns just won't be remembered
  }
}

const SHORT_LIST = 6;   // chats shown per repository before "Show all"

interface RepoChatSectionProps {
  repo: Repository;
  isActiveRepo: boolean;
  activeSessionId?: string;
  onSelectSession?: (sessionId: string) => void;
  onNewChat?: () => void;
  repoPath: string;
  isMostRecent?: boolean;
}

function RepoChatSection({ repo, isActiveRepo, activeSessionId, onSelectSession, onNewChat, repoPath, isMostRecent }: RepoChatSectionProps) {
  const [open, setOpen] = useState(isActiveRepo);
  const [sessions, setSessions] = useState<ChatSummary[]>([]);
  const [search, setSearch] = useState('');
  const [showAll, setShowAll] = useState(false);
  const [renaming, setRenaming] = useState<string | null>(null);
  const matching = sessions.filter(s => s.title.toLowerCase().includes(search.trim().toLowerCase()));
  const shown = search || showAll ? matching : matching.slice(0, SHORT_LIST);
  const router = useRouter();

  // Restore after mount: localStorage doesn't exist during the server render.
  useEffect(() => {
    const saved = readSidebarState().repoChats?.[repo.id];
    if (saved !== undefined) setOpen(saved);
  }, [repo.id]);

  const toggle = () => {
    const next = !open;
    setOpen(next);
    saveSidebarState(s => ({ ...s, repoChats: { ...s.repoChats, [repo.id]: next } }));
    if (next) router.push(repoPath);
  };

  // Load the list while it's open, and again whenever a chat changes here or in another browser
  useEffect(() => {
    if (!open) return;
    let current = true;
    const refresh = () => listChats(repo.id).then(chats => { if (current) setSessions(chats); });
    refresh();
    const unsubscribe = onChatsChanged(change => {
      if (!change.repositoryId || change.repositoryId === repo.id) refresh();
    });
    return () => { current = false; unsubscribe(); };
  }, [open, repo.id]);

  const finishRename = async (session: ChatSummary, value: string) => {
    setRenaming(null);
    const title = value.trim();
    if (!title || title === session.title) return;
    setSessions(prev => prev.map(s => (s.id === session.id ? { ...s, title } : s)));
    try {
      await renameChat(repo.id, session.id, title);
    } catch {
      setSessions(prev => prev.map(s => (s.id === session.id ? session : s)));
      toast('Could not rename the chat. Please try again.');
    }
  };

  const handleDeleteSession = (e: React.MouseEvent, sessionId: string) => {
    e.stopPropagation();
    e.preventDefault();
    deleteChat(repo.id, sessionId).catch(() => toast('Could not delete the chat. Please try again.'));
  };

  return (
    <div>
      <button
        onClick={toggle}
        className={`sidebar-item w-full ${isActiveRepo ? 'active' : ''}`}
      >
        <RepoIcon />
        <span className="flex-1 truncate text-left">{repo.name}</span>
        {repo.is_indexed && isMostRecent && (
          <span className="w-1.5 h-1.5 rounded-full bg-emerald-400 shrink-0 mr-1" title="Indexed" />
        )}
        <ChevronIcon open={open} />
      </button>

      {open && (
        <div className="mt-0.5 mb-1">
          {/* New Chat button */}
          {isActiveRepo && onNewChat && (
            <button
              onClick={onNewChat}
              className="sidebar-chat-item group flex items-center gap-2 text-indigo-400 hover:text-indigo-300"
            >
              <PlusIcon />
              <span>New Chat</span>
            </button>
          )}

          {sessions.length > SHORT_LIST && (
            <input
              type="search" value={search} onChange={e => setSearch(e.target.value)} placeholder="Find a chat" aria-label="Find a chat"
              className="input-field !text-xs !py-1.5 !px-2.5 !rounded-md my-1"
              style={{ marginLeft: '2.5rem', width: 'calc(100% - 3rem)' }}
            />
          )}
          {shown.length === 0 ? (
            <p className="px-10 py-1 text-xs" style={{ color: 'var(--text-muted)' }}>
              {search ? 'No chat matches' : 'No chats yet'}
            </p>
          ) : (
            shown.map((session) => {
              const isActive = isActiveRepo && activeSessionId === session.id;
              if (renaming === session.id) {
                return (
                  <input
                    key={session.id} autoFocus defaultValue={session.title} maxLength={200} aria-label="Chat name"
                    className="input-field !text-xs !py-1.5 !px-2.5 !rounded-md"
                    style={{ marginLeft: '2.5rem', width: 'calc(100% - 3rem)' }}
                    onFocus={e => e.target.select()}
                    onBlur={e => finishRename(session, e.target.value)}
                    onKeyDown={e => {
                      if (e.key === 'Enter') e.currentTarget.blur();
                      if (e.key === 'Escape') { e.currentTarget.value = session.title; e.currentTarget.blur(); }
                    }}
                  />
                );
              }
              return (
                <div key={session.id} className="group relative">
                  <Link
                    href={`/repositories/${repo.id}?session=${session.id}`}
                    onClick={() => onSelectSession?.(session.id)}
                    title={session.title}
                    className={`sidebar-chat-item group-hover:pr-14 group-focus-within:pr-14 ${isActive ? 'active' : ''}`}
                  >
                    <ChatIcon />
                    <span className="flex-1 truncate">{session.title}</span>
                  </Link>
                  <div className="absolute right-2 top-1/2 -translate-y-1/2 flex gap-1 opacity-0 group-hover:opacity-100 group-focus-within:opacity-100 transition-opacity text-fg-muted">
                    <button onClick={() => setRenaming(session.id)} className="p-0.5 rounded hover:text-fg" title="Rename chat" aria-label="Rename chat">
                      <PencilIcon />
                    </button>
                    <button onClick={(e) => handleDeleteSession(e, session.id)} className="p-0.5 rounded hover:text-danger" title="Delete chat" aria-label="Delete chat">
                      <TrashIcon />
                    </button>
                  </div>
                </div>
              );
            })
          )}
          {!search && sessions.length > SHORT_LIST && (
            <button onClick={() => setShowAll(all => !all)} className="sidebar-chat-item">
              {showAll ? 'Show fewer' : `Show all ${sessions.length}`}
            </button>
          )}
        </div>
      )}
    </div>
  );
}

export function Sidebar({
  projects = [],
  repositories = [],
  onNewChat,
  activeRepoId,
  activeSessionId,
  onSelectSession,
  className = '',
}: SidebarProps) {
  const router = useRouter();
  const pathname = usePathname();
  const user = useUser();
  const [projectsOpen, setProjectsOpen] = useState(() => pathname.startsWith('/projects'));
  const [reposOpen, setReposOpen] = useState(() => !pathname.startsWith('/projects'));

  // Open the sections the user left open (restored after mount: localStorage doesn't exist during the
  // server render), plus whichever one holds the current page. Never closes a section by itself.
  useEffect(() => {
    const saved = readSidebarState();
    const onProjects = pathname.startsWith('/projects');
    const onRepos = pathname.startsWith('/repositories');
    if (saved.projects !== undefined || onProjects) setProjectsOpen(!!saved.projects || onProjects);
    if (saved.repos !== undefined || onRepos) setReposOpen(!!saved.repos || onRepos);
  }, [pathname]);

  const toggleProjects = () => {
    const next = !projectsOpen;
    setProjectsOpen(next);
    saveSidebarState(s => ({ ...s, projects: next }));
  };
  const toggleRepos = () => {
    const next = !reposOpen;
    setReposOpen(next);
    saveSidebarState(s => ({ ...s, repos: next }));
  };

  const handleLogout = () => {
    localStorage.removeItem('token');
    localStorage.removeItem('user');
    router.push('/');
  };

  const isDashboard = pathname === '/dashboard';

  return (
    <aside className={`sidebar ${className}`}>
      {/* Header */}
      <div className="px-4 pt-5 pb-3 shrink-0">
        <div className="flex items-center gap-3 mb-4">
          <div className="w-8 h-8 shrink-0 flex items-center justify-center">
            <img src="/logo.png" alt="Adra-AI" className="w-8 h-8 rounded-lg object-contain" />
          </div>
          <Link href="/dashboard" className="text-base font-bold text-fg font-heading tracking-tight hover:opacity-80 transition-opacity">
            Adra-AI
          </Link>
        </div>
      </div>

      <div className="divider mx-4 my-0" />

      {/* Navigation */}
      <nav className="flex-1 overflow-y-auto px-2 py-3 space-y-0.5">
        {/* Dashboard link */}
        <Link
          href="/dashboard"
          className={`sidebar-item ${isDashboard ? 'active' : ''}`}
        >
          <DashboardIcon />
          <span>Dashboard</span>
        </Link>

        {/* Projects Section */}
        {projects.length > 0 && (
          <div className="mt-2">
            <button
              onClick={toggleProjects}
              className="sidebar-section-title flex items-center gap-2 w-full hover:text-fg transition-colors"
            >
              <ChevronIcon open={projectsOpen} />
              Projects
              <span className="ml-auto badge badge-zinc">{projects.length}</span>
            </button>

            {projectsOpen && (
              <div className="mt-1 space-y-0.5">
                {projects.map((project) => (
                  <Link
                    key={project.id}
                    href={`/projects/${project.id}`}
                    className={`sidebar-item ${pathname === `/projects/${project.id}` ? 'active' : ''}`}
                  >
                    <FolderIcon />
                    <span className="flex-1 truncate">{project.name}</span>
                    {project.status !== 'completed' && (
                      <span className={`badge text-[10px] ${
                        project.status === 'in_progress' ? 'badge-blue' :
                        project.status === 'failed' ? 'badge-red' : 'badge-zinc'
                      }`}>
                        {project.status === 'in_progress' ? 'running' : project.status}
                      </span>
                    )}
                  </Link>
                ))}

              </div>
            )}
          </div>
        )}

        {/* Repositories Section */}
        <div className="mt-2">
          <button
            onClick={toggleRepos}
            className="sidebar-section-title flex items-center gap-2 w-full hover:text-fg transition-colors"
          >
            <ChevronIcon open={reposOpen} />
            Repositories
            <span className="ml-auto badge badge-zinc">{repositories.length}</span>
          </button>

          {reposOpen && (
            <div className="mt-1 space-y-0.5">
              {(() => {
                const mostRecentRepo = [...repositories].sort((a, b) => {
                  const timeA = a.created_at ? new Date(a.created_at).getTime() : 0;
                  const timeB = b.created_at ? new Date(b.created_at).getTime() : 0;
                  return timeB - timeA;
                })[0];
                return repositories.map((repo) => (
                  <RepoChatSection
                    key={repo.id}
                    repo={repo}
                    isActiveRepo={activeRepoId === repo.id}
                    activeSessionId={activeSessionId}
                    onSelectSession={onSelectSession}
                    onNewChat={onNewChat}
                    repoPath={`/repositories/${repo.id}`}
                    isMostRecent={mostRecentRepo && mostRecentRepo.id === repo.id}
                  />
                ));
              })()}

              {repositories.length === 0 && (
                <p className="px-3 py-2 text-xs" style={{ color: 'var(--text-muted)' }}>
                  No repositories yet
                </p>
              )}
            </div>
          )}
        </div>
      </nav>

      {/* User footer */}
      <div className="shrink-0 px-2 pb-4">
        <div className="divider mx-2 mb-3" />
        <div className="flex items-center gap-3 px-2 py-2 rounded-xl hover:bg-[var(--bg-hover)] transition-colors group cursor-default">
          <div
            className="w-8 h-8 rounded-full flex items-center justify-center shrink-0 text-sm font-semibold"
            style={{ background: 'var(--accent-light)', color: 'var(--text-accent)', border: '1px solid var(--border-hover)' }}
          >
            {user?.name?.[0]?.toUpperCase() || 'U'}
          </div>
          <div className="flex-1 min-w-0">
            <p className="text-xs font-medium text-fg truncate">{user?.name || 'User'}</p>
            <p className="text-xs truncate" style={{ color: 'var(--text-muted)' }}>{user?.email || ''}</p>
          </div>
          <button
            onClick={handleLogout}
            title="Sign out"
            className="p-1.5 rounded-lg hover:bg-[var(--bg-active)] transition-colors hover:text-danger"
            style={{ color: 'var(--text-secondary)' }}
          >
            <LogoutIcon />
          </button>
        </div>
      </div>
    </aside>
  );
}
