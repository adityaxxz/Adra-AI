'use client';

import { useEffect, useState, useCallback } from 'react';
import { createPortal } from 'react-dom';
import Link from 'next/link';
import { useRouter, usePathname } from 'next/navigation';
import { projectsAPI, repositoriesAPI } from '../api-client';
import { DeleteDialog } from './DeleteDialog';
import { DeleteProjectDialog } from './DeleteProjectDialog';
import { DeleteRepositoryDialog } from './DeleteRepositoryDialog';
import { ProfileMenu } from './ProfileMenu';
import { RowMenu } from './RowMenu';
import { downloadProject, downloadRepository } from '../lib/downloads';
import { setSidebarOpen, useSidebarOpen } from '../lib/sidebarDrawer';
import { toast } from '../lib/toast';
import { useEscape } from '../lib/useEscape';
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
  /** A project or repository was renamed here, or deleted (name: null). */
  onListChange?: (change: { id: string; name: string | null }) => void;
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
        d="M4 19.5v-15A2.5 2.5 0 016.5 2H20v20H6.5a2.5 2.5 0 010-5H20" />
    </svg>
  );
}

function ChatIcon({ className = 'w-3.5 h-3.5' }) {
  return (
    <svg className={`${className} shrink-0`} fill="none" stroke="currentColor" viewBox="0 0 24 24">
      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2}
        d="M21 15a2 2 0 01-2 2H7l-4 4V5a2 2 0 012-2h14a2 2 0 012 2v10zM8 8h8M8 12h5" />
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
    <svg className="w-4 h-4 shrink-0" fill="none" stroke="currentColor" viewBox="0 0 24 24">
      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2}
        d="M19 7l-.867 12.142A2 2 0 0116.138 21H7.862a2 2 0 01-1.995-1.858L5 7m5 4v6m4-6v6m1-10V4a1 1 0 00-1-1h-4a1 1 0 00-1 1v3M4 7h16" />
    </svg>
  );
}

function PencilIcon() {
  return (
    <svg className="w-4 h-4 shrink-0" fill="none" stroke="currentColor" viewBox="0 0 24 24">
      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2}
        d="M15.232 5.232l3.536 3.536M9 13l6.586-6.586a2 2 0 112.828 2.828L11.828 15.828 8 16.5l1-3.5zM19 20H5" />
    </svg>
  );
}

function DownloadIcon() {
  return (
    <svg className="w-4 h-4 shrink-0" fill="none" stroke="currentColor" viewBox="0 0 24 24">
      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M4 16v2a2 2 0 002 2h12a2 2 0 002-2v-2M12 4v11m0 0l-4-4m4 4l4-4" />
    </svg>
  );
}

/** Takes a row's place while its name is edited. Enter or clicking away saves, Esc keeps the old name. */
function RenameInput({ name, label, indent, onDone }: {
  name: string; label: string; indent?: boolean; onDone: (name: string | null) => void;   // null: unchanged
}) {
  return (
    <input
      autoFocus defaultValue={name} maxLength={200} aria-label={label}
      className="input-field !text-[13px] !py-1.5 !px-2.5 !rounded-md"
      style={indent ? { marginLeft: '2.5rem', width: 'calc(100% - 3rem)' } : undefined}
      onFocus={e => e.target.select()}
      onBlur={e => {
        const value = e.target.value.trim();
        onDone(value && value !== name ? value : null);
      }}
      onKeyDown={e => {
        if (e.key === 'Enter') e.currentTarget.blur();
        if (e.key === 'Escape') { e.currentTarget.value = name; e.currentTarget.blur(); }
      }}
    />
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
  onRename: () => void;
  onDelete: () => void;
}

function RepoChatSection({ repo, isActiveRepo, activeSessionId, onSelectSession, onNewChat, repoPath, isMostRecent, onRename, onDelete }: RepoChatSectionProps) {
  const [open, setOpen] = useState(isActiveRepo);
  const [sessions, setSessions] = useState<ChatSummary[]>([]);
  const [search, setSearch] = useState('');
  const [showAll, setShowAll] = useState(false);
  const [renaming, setRenaming] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<ChatSummary | null>(null);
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

  const finishRename = async (session: ChatSummary, title: string | null) => {
    setRenaming(null);
    if (!title) return;
    setSessions(prev => prev.map(s => (s.id === session.id ? { ...s, title } : s)));
    try {
      await renameChat(repo.id, session.id, title);
    } catch {
      setSessions(prev => prev.map(s => (s.id === session.id ? session : s)));
      toast('Could not rename the chat. Please try again.');
    }
  };

  const handleDeleteSession = (sessionId: string) => {
    setDeleting(null);
    deleteChat(repo.id, sessionId).catch(() => toast('Could not delete the chat. Please try again.'));
  };

  return (
    <div>
      <div className="sidebar-row">
        <button
          onClick={toggle}
          title={repo.name}
          className={`sidebar-item w-full ${isActiveRepo ? 'active' : ''}`}
        >
          <RepoIcon />
          <span className="flex-1 truncate text-left">{repo.name}</span>
          <span className="row-menu-space">
            {repo.is_indexed && isMostRecent && <span className="block w-1.5 h-1.5 rounded-full bg-emerald-400" title="Indexed" />}
          </span>
          <ChevronIcon open={open} />
        </button>
        <RowMenu
          label={`Options for ${repo.name}`}
          items={[
            { label: 'Rename', icon: <PencilIcon />, onSelect: onRename },
            { label: 'Download', icon: <DownloadIcon />, onSelect: () => { downloadRepository(repo); } },
            { label: 'Delete', icon: <TrashIcon />, onSelect: onDelete, danger: true },
          ]}
        />
      </div>

      {open && (
        <div className="mt-0.5 mb-1">
          {/* New Chat button */}
          {isActiveRepo && onNewChat && (
            <button
              onClick={onNewChat}
              data-closes-menu
              className="sidebar-chat-item group flex items-center gap-2 !text-accent font-medium"
            >
              <PlusIcon />
              <span>New Chat</span>
            </button>
          )}

          {sessions.length > SHORT_LIST && (
            <input
              type="search" value={search} onChange={e => setSearch(e.target.value)} placeholder="Find a chat" aria-label="Find a chat"
              className="input-field !text-[13px] !py-1.5 !px-2.5 !rounded-md my-1"
              style={{ marginLeft: '2.5rem', width: 'calc(100% - 3rem)' }}
            />
          )}
          {shown.length === 0 ? (
            <p className="px-10 py-1 text-[13px]" style={{ color: 'var(--text-muted)' }}>
              {search ? 'No chat matches' : 'No chats yet'}
            </p>
          ) : (
            shown.map((session) => {
              const isActive = isActiveRepo && activeSessionId === session.id;
              if (renaming === session.id) {
                return (
                  <RenameInput key={session.id} name={session.title} label="Chat name" indent onDone={title => finishRename(session, title)} />
                );
              }
              return (
                <div key={session.id} className="sidebar-row">
                  <Link
                    href={`/repositories/${repo.id}?session=${session.id}`}
                    onClick={() => onSelectSession?.(session.id)}
                    title={session.title}
                    className={`sidebar-chat-item ${isActive ? 'active' : ''}`}
                  >
                    <ChatIcon />
                    <span className="flex-1 truncate">{session.title}</span>
                  </Link>
                  <RowMenu
                    label={`Options for ${session.title}`}
                    items={[
                      { label: 'Rename', icon: <PencilIcon />, onSelect: () => setRenaming(session.id) },
                      { label: 'Delete', icon: <TrashIcon />, onSelect: () => setDeleting(session), danger: true },
                    ]}
                  />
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

      {deleting && createPortal(
        <DeleteDialog title="Delete chat" onDelete={() => handleDeleteSession(deleting.id)} onClose={() => setDeleting(null)}>
          This deletes the chat “{deleting.title}”. Changes it made to the files stay.
        </DeleteDialog>, document.body)}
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
  onListChange,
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

  // Projects and repositories renamed (id: new name) or deleted (id: null) here, over the lists the page loaded
  const [changed, setChanged] = useState<Record<string, string | null>>({});
  const [renaming, setRenaming] = useState<string | null>(null);
  const [deletingProject, setDeletingProject] = useState<Project | null>(null);
  const [deletingRepo, setDeletingRepo] = useState<Repository | null>(null);
  const current = <T extends { id: string; name: string }>(list: T[]): T[] =>
    list.filter(item => changed[item.id] !== null).map(item => ({ ...item, name: changed[item.id] ?? item.name }));
  const shownProjects = current(projects);
  const shownRepos = current(repositories);

  const rename = async (item: { id: string; name: string }, name: string | null, kind: 'project' | 'repository') => {
    setRenaming(null);
    if (!name) return;
    setChanged(c => ({ ...c, [item.id]: name }));
    try {
      await (kind === 'project' ? projectsAPI.renameProject(item.id, name) : repositoriesAPI.renameRepository(item.id, name));
      onListChange?.({ id: item.id, name });
    } catch {
      setChanged(c => ({ ...c, [item.id]: item.name }));
      toast(`Could not rename the ${kind}. Please try again.`);
    }
  };

  const deleted = (id: string, page: string) => {
    setDeletingProject(null);
    setDeletingRepo(null);
    setChanged(c => ({ ...c, [id]: null }));
    if (pathname === page) router.push('/dashboard');
    else onListChange?.({ id, name: null });
  };

  const handleLogout = () => {
    localStorage.removeItem('token');
    localStorage.removeItem('user');
    router.push('/');
  };

  const isDashboard = pathname === '/dashboard';

  const drawerOpen = useSidebarOpen();
  useEscape(drawerOpen, () => setSidebarOpen(false));

  return (
    <>
    <div className="sidebar-backdrop" data-open={drawerOpen} onClick={() => setSidebarOpen(false)} />
    <aside
      className={`sidebar ${className}`} data-open={drawerOpen}
      onClick={e => { if ((e.target as HTMLElement).closest('a, [data-closes-menu]')) setSidebarOpen(false); }}   // it covers the page it leads to
    >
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
          className={`sidebar-item sidebar-dashboard ${isDashboard ? 'active' : ''}`}
        >
          <DashboardIcon />
          <span>Dashboard</span>
        </Link>

        {/* Projects Section */}
        {shownProjects.length > 0 && (
          <div className="mt-2">
            <button
              onClick={toggleProjects}
              className="sidebar-section-title flex items-center gap-2 w-full hover:text-fg transition-colors"
            >
              <ChevronIcon open={projectsOpen} />
              Projects
              <span className="ml-auto badge badge-zinc">{shownProjects.length}</span>
            </button>

            {projectsOpen && (
              <div className="mt-1 pl-5 space-y-0.5">
                {shownProjects.map((project) => renaming === project.id ? (
                  <RenameInput key={project.id} name={project.name} label="Project name" onDone={name => rename(project, name, 'project')} />
                ) : (
                  <div key={project.id} className="sidebar-row">
                    <Link
                      href={`/projects/${project.id}`}
                      title={project.name}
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
                    <RowMenu
                      label={`Options for ${project.name}`}
                      items={[
                        { label: 'Rename', icon: <PencilIcon />, onSelect: () => setRenaming(project.id) },
                        ...(project.status === 'completed' ? [{ label: 'Download', icon: <DownloadIcon />, onSelect: () => { downloadProject(project); } }] : []),
                        { label: 'Delete', icon: <TrashIcon />, onSelect: () => setDeletingProject(project), danger: true },
                      ]}
                    />
                  </div>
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
            <span className="ml-auto badge badge-zinc">{shownRepos.length}</span>
          </button>

          {reposOpen && (
            <div className="mt-1 pl-5 space-y-0.5">
              {(() => {
                const mostRecentRepo = [...shownRepos].sort((a, b) => {
                  const timeA = a.created_at ? new Date(a.created_at).getTime() : 0;
                  const timeB = b.created_at ? new Date(b.created_at).getTime() : 0;
                  return timeB - timeA;
                })[0];
                return shownRepos.map((repo) => renaming === repo.id ? (
                  <RenameInput key={repo.id} name={repo.name} label="Repository name" onDone={name => rename(repo, name, 'repository')} />
                ) : (
                  <RepoChatSection
                    key={repo.id}
                    repo={repo}
                    isActiveRepo={activeRepoId === repo.id}
                    activeSessionId={activeSessionId}
                    onSelectSession={onSelectSession}
                    onNewChat={onNewChat}
                    repoPath={`/repositories/${repo.id}`}
                    isMostRecent={mostRecentRepo && mostRecentRepo.id === repo.id}
                    onRename={() => setRenaming(repo.id)}
                    onDelete={() => setDeletingRepo(repo)}
                  />
                ));
              })()}

              {shownRepos.length === 0 && (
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
        <ProfileMenu user={user} onLogout={handleLogout} />
      </div>
    </aside>
    {deletingProject && createPortal(
      <DeleteProjectDialog
        project={deletingProject} onDeleted={() => deleted(deletingProject.id, `/projects/${deletingProject.id}`)} onClose={() => setDeletingProject(null)}
      />, document.body)}
    {deletingRepo && createPortal(
      <DeleteRepositoryDialog
        repository={deletingRepo} onDeleted={() => deleted(deletingRepo.id, `/repositories/${deletingRepo.id}`)} onClose={() => setDeletingRepo(null)}
      />, document.body)}
    </>
  );
}
