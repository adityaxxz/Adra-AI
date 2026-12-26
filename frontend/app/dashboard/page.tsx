'use client';

import { useCallback, useEffect, useState } from 'react';
import { useRouter } from 'next/navigation';
import Link from 'next/link';
import { accountAPI, projectsAPI, repositoriesAPI, type MyLimits } from '../../api-client';
import { listRecentChats, onChatsChanged, type RecentChat } from '../../lib/chatStorage';
import { timeAgo } from '../../lib/time';
import { MenuButton } from '../../components/MenuButton';
import { Sidebar } from '../../components/Sidebar';
import { StartBox } from '../../components/StartBox';
import { LoadingScreen } from '../../components/LoadingScreen';

interface Project { id: string; name: string; status: string }
interface Repository { id: string; name: string; is_indexed: boolean; provider: string; created_at: string }

export default function Dashboard() {
  const router = useRouter();
  const [projects, setProjects] = useState<Project[]>([]);
  const [repositories, setRepositories] = useState<Repository[]>([]);
  const [recentChats, setRecentChats] = useState<RecentChat[]>([]);
  const [limits, setLimits] = useState<MyLimits | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadFailed, setLoadFailed] = useState(false);

  const loadData = useCallback(async () => {
    // Without these two the page still works, so a failure here is not shown.
    const extras = Promise.all([
      listRecentChats().then(setRecentChats).catch(console.error),
      accountAPI.getLimits().then(setLimits).catch(console.error),
    ]);
    try {
      const [p, r] = await Promise.all([projectsAPI.listProjects(), repositoriesAPI.listRepositories(), extras]);
      setProjects(p);
      setRepositories(r);
      setLoadFailed(false);
    } catch (e) {
      console.error(e);
      setLoadFailed(true);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!localStorage.getItem('token')) { router.push('/'); return; }
    loadData();
  }, [router, loadData]);

  // A chat renamed or deleted in the sidebar, or continued in another browser
  useEffect(() => onChatsChanged(() => { listRecentChats().then(setRecentChats).catch(console.error); }), []);

  if (loading) return <LoadingScreen label="Loading dashboard…" />;

  return (
    <div className="min-h-screen flex" style={{ background: 'var(--bg-base)' }}>
      <Sidebar projects={projects} repositories={repositories} onListChange={loadData} />

      <main className="beside-sidebar flex-1 min-w-0 flex flex-col">
        <MenuButton className="mt-3 ml-3" />
        <div className="flex-1 w-full max-w-3xl mx-auto px-4 sm:px-6 pt-[clamp(1.5rem,14vh,10rem)] pb-12">
          {loadFailed && (
            <div className="card p-4 mb-10 flex items-center justify-between gap-4 text-sm text-fg-secondary">
              Your projects and repositories could not be loaded.
              <button onClick={loadData} className="btn-soft">Try again</button>
            </div>
          )}

          <h1 className="mb-6 text-center text-2xl sm:text-3xl font-bold tracking-tight text-fg">What are we working on?</h1>
          <StartBox limits={limits} />

          {recentChats.length > 0 && (
            <section className="mt-12">
              <h2 className="recent-title">Continue where you left off</h2>
              <ul>
                {recentChats.map(chat => (
                  <li key={chat.id}>
                    <Link href={`/repositories/${chat.repositoryId}?session=${chat.id}`} className="recent-chat">
                      <span className="flex-1 min-w-0 truncate text-sm text-fg">{chat.title}</span>
                      <span className="max-w-[30%] truncate text-xs text-fg-secondary">{chat.repositoryName}</span>
                      <span className="w-16 shrink-0 text-right text-xs text-fg-secondary">{timeAgo(chat.updatedAt)}</span>
                    </Link>
                  </li>
                ))}
              </ul>
            </section>
          )}
        </div>
      </main>
    </div>
  );
}
