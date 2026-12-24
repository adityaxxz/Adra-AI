'use client';

import { useEffect, useRef, useState } from 'react';
import { useRouter, useParams } from 'next/navigation';
import Link from 'next/link';
import { accountAPI, projectsAPI, generationAPI, repositoriesAPI } from '../../../api-client';
import { downloadProject } from '../../../lib/downloads';
import { leaveFirstMessage } from '../../../lib/firstMessage';
import { toast } from '../../../lib/toast';
import { userErrorMessage } from '../../../lib/apiError';
import { DeleteDialog } from '../../../components/DeleteDialog';
import { useWebSocket } from '../../../websocket-hook';
import { BuildLog, BuiltFiles, NOTHING_YET, duration, nextSteps, type BuildSteps } from '../../../components/BuildLog';
import { ChatInput, type Mode } from '../../../components/ChatInput';
import { AIAvatar } from '../../../components/ChatMessage';
import { FilePanel } from '../../../components/FilePanel';
import { MenuButton } from '../../../components/MenuButton';
import { ProjectPrompt } from '../../../components/ProjectPrompt';
import { Sidebar } from '../../../components/Sidebar';

interface Project {
  id: string;
  name: string;
  description: string | null;
  prompt: string;
  files: Record<string, string | null>;
  status: string;
  error_message: string | null;
  integration_fixes: number;
  created_at: string;
  updated_at: string | null;
  started_at: string | null;
  completed_at: string | null;
  repository_id: string | null;
  can_edit_prompt: boolean;
}

export default function ProjectPage() {
  const router = useRouter();
  const params = useParams();
  const projectId = params.id as string;

  const [project, setProject] = useState<Project | null>(null);
  const [loading, setLoading] = useState(true);
  const [starting, setStarting] = useState(false);
  const [startError, setStartError] = useState<string | null>(null);   // why the last build could not start
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [downloading, setDownloading] = useState(false);
  const [showFiles, setShowFiles] = useState(false);
  const [openFile, setOpenFile] = useState<string | null>(null);   // in the file panel; null shows the list
  const [message, setMessage] = useState('');
  const [mode, setMode] = useState<Mode>('ask');
  const [sending, setSending] = useState(false);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const [userName, setUserName] = useState<string>();
  const [deleting, setDeleting] = useState<{ lastProject: boolean } | null>(null);
  const [sidebarProjects, setSidebarProjects] = useState<any[]>([]);
  const [sidebarRepos, setSidebarRepos] = useState<any[]>([]);

  // WebSocket connection for real-time progress
  const { latestMessage } = useWebSocket(sessionId || '');

  useEffect(() => {
    loadProject();
    loadSidebarData();
    try { setUserName(JSON.parse(localStorage.getItem('user') || '{}').name); } catch {}
  }, [projectId]);

  const loadSidebarData = async () => {
    try {
      const [p, r] = await Promise.all([
        projectsAPI.listProjects().catch(() => []),
        repositoriesAPI.listRepositories().catch(() => []),
      ]);
      setSidebarProjects(p);
      setSidebarRepos(r);
    } catch {}
  };

  // Auto-refresh project data when generation completes via WebSocket
  useEffect(() => {
    if (latestMessage && (latestMessage.type === 'complete' || latestMessage.step === 'complete')) {
      loadProject();
      loadSidebarData();   // the sidebar's status badge would otherwise stay "pending"
    }
  }, [latestMessage]);

  // Arriving from the dashboard's box (?start=1): start generating once. The flag is dropped from the URL first, so a
  // reload never starts a second run; a project that isn't pending (already started) is left alone.
  const autoStarted = useRef(false);
  useEffect(() => {
    if (!project || autoStarted.current) return;
    if (new URLSearchParams(window.location.search).get('start') !== '1') return;
    autoStarted.current = true;
    router.replace(`/projects/${projectId}`);
    if (project.status === 'pending') build(project.prompt);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [project]);

  // What the run has done so far. Other frames (step counters, agent updates) don't change it.
  const [steps, setSteps] = useState<BuildSteps>(NOTHING_YET);
  useEffect(() => {
    const line = latestMessage?.type === 'progress' && latestMessage.step === 'progress' ? latestMessage.message : undefined;
    if (line) setSteps(prev => nextSteps(prev, line));
  }, [latestMessage]);

  // Safety net for a missed WebSocket "complete" (dropped connection, or a reload just as the run ends): while the
  // project is running, re-read its status every 5 s and leave the running state as soon as it changes.
  useEffect(() => {
    if (project?.status !== 'in_progress') return;
    const timer = setInterval(async () => {
      try {
        const data = await projectsAPI.getProject(projectId);
        if (data.status !== 'in_progress') {
          setProject(data);
          loadSidebarData();
        }
      } catch {}
    }, 5000);
    return () => clearInterval(timer);
  }, [project?.status, projectId]);

  const loadProject = async () => {
    try {
      const data = await projectsAPI.getProject(projectId);
      setProject(data);

      // While it is being built, connect to the run
      if (data.status === 'in_progress') {
        try {
          const sessions = await generationAPI.listSessions(10);
          const projectSession = sessions.find((s: any) => s.project_id === projectId);
          if (projectSession) {
            // GET /sessions returns `id`. Reading `session_id` gave undefined, which closed the run's WebSocket a second
            // in, so the page never received "complete" and sat on "Initializing..." until reloaded.
            setSessionId(projectSession.id);
          }
        } catch (error) {
          console.log('Could not fetch session for in-progress project');
        }
      }
    } catch (error) {
      console.error('Failed to load project:', error);
    } finally {
      setLoading(false);
    }
  };

  /** Start building from `prompt`. False if it was refused; the page then says why. */
  const build = async (prompt: string): Promise<boolean> => {
    if (!project || starting) return false;
    setStarting(true);
    setStartError(null);
    setSteps(NOTHING_YET);
    try {
      // Pre-generate session ID to allow WebSocket connection before generation begins
      const newSessionId = `generation-${Date.now()}-${Math.random().toString(36).slice(2, 11)}`;
      setSessionId(newSessionId);
      await new Promise(r => setTimeout(r, 500));   // for the WebSocket to connect
      await generationAPI.startGeneration({
        prompt, mode: 'generation', project_id: project.id, recursion_limit: 100, session_id: newSessionId,
      });
      await loadProject();
      loadSidebarData();
      return true;
    } catch (error) {
      console.error('Failed to start generation:', error);
      setStartError(userErrorMessage(error, 'The build could not start. Please try again.'));
      return false;
    } finally {
      setStarting(false);
    }
  };

  const askToDelete = async () => {
    // Someone who can't create another project should know that before deleting this one
    const limits = await accountAPI.getLimits().catch(() => null);
    setDeleting({ lastProject: limits?.can_create_project === false });
  };

  // Asking about or changing the code happens in the repository chat: copy the project into a repository (once), and leave
  // the message there. That page indexes the code first, then sends it.
  const continueInChat = async () => {
    if (!project || sending) return;
    setSending(true);
    try {
      const { repository_id } = await projectsAPI.openAsRepository(project.id);
      leaveFirstMessage({ repositoryId: repository_id, text: message.trim(), mode });
      router.push(`/repositories/${repository_id}`);
    } catch (error) {
      console.error(error);
      toast(userErrorMessage(error, 'Could not open the chat. Please try again.'));
      setSending(false);
    }
  };

  const handleDownload = async () => {
    if (!project || downloading) return;
    setDownloading(true);
    await downloadProject(project);
    setDownloading(false);
  };

  const confirmDeleteAction = async () => {
    if (!project) return;
    try {
      await projectsAPI.deleteProject(project.id);
      router.push('/dashboard');
    } catch (error: any) {
      console.error('Failed to delete project:', error);
      toast(userErrorMessage(error, 'Failed to delete project. Please try again.'));
      setDeleting(null);
    }
  };

  if (loading) {
    return (
      <div className="loading-screen">
        <div className="flex flex-col items-center gap-4">
          <div className="w-10 h-10 rounded-full border-2 border-t-indigo-500 border-indigo-500/20 animate-spin" />
          <p className="text-sm" style={{ color: 'var(--text-muted)' }}>Loading project…</p>
        </div>
      </div>
    );
  }

  if (!project) {
    return (
      <div className="min-h-screen flex items-center justify-center" style={{ background: 'var(--bg-base)' }}>
        <div className="text-center">
          <h1 className="text-xl font-bold text-fg mb-3">Project Not Found</h1>
          <Link href="/dashboard" className="btn-primary text-sm">Back to Dashboard</Link>
        </div>
      </div>
    );
  }

  const files = project.files ?? {};
  const fileCount = Object.keys(files).length;
  const building = starting || project.status === 'in_progress';
  const error = building ? null : startError ?? (project.status === 'failed' ? project.error_message ?? 'The build failed. Please try again.' : null);
  const seconds = (Date.parse(project.completed_at ?? '') - Date.parse(project.started_at ?? '')) / 1000;
  const built = project.status === 'completed' && fileCount > 0;
  const canChat = built && !building && !sending;
  const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? '' : 's'}`;

  return (
    <div className="flex app-screen overflow-hidden" style={{ background: 'var(--bg-base)' }}>
      <Sidebar projects={sidebarProjects} repositories={sidebarRepos} />

      <main className="beside-sidebar flex-1 min-w-0 flex flex-col overflow-hidden">
        <header className="shrink-0 flex items-center gap-2 px-3 sm:px-6 py-3 sm:py-3.5 border-b border-line">
          <MenuButton />
          <div className="flex-1 min-w-0 mr-2">
            <h1 className="text-base font-semibold text-fg truncate" title={project.name}>{project.name}</h1>
            <p className="text-xs text-fg-secondary truncate">Project created {new Date(project.created_at).toLocaleDateString(undefined, { day: 'numeric', month: 'long', year: 'numeric' })}</p>
          </div>
          {fileCount > 0 && (
            <>
              <button onClick={() => setShowFiles(open => !open)} aria-expanded={showFiles} aria-label="Files" className={`btn-soft ${showFiles ? 'is-on' : ''}`}>
                <svg className="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
                  <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M3 7v10a2 2 0 002 2h14a2 2 0 002-2V9a2 2 0 00-2-2h-6l-2-2H5a2 2 0 00-2 2z" />
                </svg>
                <span className="wide-only">Files</span>
              </button>
              <button onClick={handleDownload} disabled={downloading} className="btn-soft" title="Download the files as a ZIP" aria-label="Download" id="download-project-btn">
                <svg className="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
                  <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M4 16v2a2 2 0 002 2h12a2 2 0 002-2v-2M12 4v12m0 0l-4-4m4 4l4-4" />
                </svg>
                <span className="wide-only">{downloading ? 'Zipping…' : 'Download'}</span>
              </button>
            </>
          )}
          <button onClick={askToDelete} className="btn-danger !rounded-lg p-2" title="Delete project" aria-label="Delete project">
            <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2}
                d="M19 7l-.867 12.142A2 2 0 0116.138 21H7.862a2 2 0 01-1.995-1.858L5 7m5 4v6m4-6v6m1-10V4a1 1 0 00-1-1h-4a1 1 0 00-1 1v3M4 7h16" />
            </svg>
          </button>
        </header>

        <div className="relative flex-1 min-h-0 flex">
          <div className="flex-1 min-w-0 flex flex-col">
            <div className="flex-1 overflow-y-auto px-4 sm:px-6 py-6 sm:py-8">
              <div className="chat-column flex flex-col gap-8">
                <ProjectPrompt
                  prompt={project.prompt}
                  userName={userName}
                  fileCount={fileCount}
                  hasChatCopy={!!project.repository_id}
                  onRebuild={project.can_edit_prompt && !building ? build : undefined}
                  onDownload={handleDownload}
                />

                <div className="flex gap-3">
                  <AIAvatar />
                  <div className="flex-1 min-w-0 pt-0.5">
                    {building ? <BuildLog steps={steps} startedAt={starting ? null : project.started_at} /> : (
                      <>
                        {error && (
                          <div role="alert" className="flex flex-wrap items-center gap-x-4 gap-y-3">
                            <p className="text-sm leading-relaxed text-danger">{error}</p>
                            {project.status !== 'completed' && <button onClick={() => build(project.prompt)} className="btn-secondary !px-4 !py-1.5">Try again</button>}
                          </div>
                        )}
                        {built ? (
                          <p className={`text-sm leading-relaxed text-fg ${error ? 'mt-3' : ''}`}>
                            Built {plural(fileCount, 'file')}{seconds >= 0 && ` in ${duration(seconds)}`}.
                            {project.integration_fixes > 0 && ` The final check fixed ${plural(project.integration_fixes, 'problem')}.`}
                            {project.error_message && ` ${project.error_message}`}
                          </p>
                        ) : fileCount > 0 ? (
                          <p className="mt-3 text-sm leading-relaxed text-fg-secondary">The files from your last successful build are still here.</p>
                        ) : !error && (
                          <div className="flex flex-wrap items-center gap-4">
                            <p className="text-sm text-fg">{project.status === 'completed' ? 'The build finished without writing any files.' : 'This isn’t built yet.'}</p>
                            <button onClick={() => build(project.prompt)} className="btn-primary !px-4 !py-2">Build it</button>
                          </div>
                        )}
                        {fileCount > 0 && (
                          <BuiltFiles files={files} openFile={showFiles ? openFile : null} onOpen={path => { setOpenFile(path); setShowFiles(true); }} />
                        )}
                        {built && project.repository_id && (
                          <p className="mt-5 text-sm leading-relaxed text-fg-secondary">
                            You have a chat about this project, with its own copy of the files.{' '}
                            <Link href={`/repositories/${project.repository_id}`} className="font-medium text-accent hover:underline">Open the chat</Link>
                          </p>
                        )}
                      </>
                    )}
                  </div>
                </div>
              </div>
            </div>

            <div className="shrink-0 px-3 sm:px-6 pb-3 sm:pb-5 pt-2">
              <ChatInput
                inputRef={inputRef} value={message} onChange={setMessage} mode={mode} onMode={built ? setMode : undefined} onSend={continueInChat}
                disabled={!canChat} busy={sending}
                placeholder={!built || building ? 'You can ask about it and change it once it is built'
                  : mode === 'ask' ? 'Ask a question…' : 'Describe a change…'}
              />
            </div>
          </div>

          {showFiles && fileCount > 0 && (
            <FilePanel files={files} openFile={openFile} onOpenFile={setOpenFile} onClose={() => { setShowFiles(false); setOpenFile(null); }} />
          )}
        </div>
      </main>

      {deleting && (
        <DeleteDialog title={`Delete ${project.name}`} onDelete={confirmDeleteAction} onClose={() => setDeleting(null)}>
          This deletes the project and all its generated files.{deleting.lastProject && ' You will not be able to create another one.'}
        </DeleteDialog>
      )}
    </div>
  );
}
