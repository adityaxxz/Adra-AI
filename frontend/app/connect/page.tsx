'use client';

/** Keys that let Claude Code, Cursor or the Claude app read the user's repositories (backend/access_keys.py, backend/mcp_server.py). */
import { useCallback, useEffect, useState, type FormEvent } from 'react';
import { useRouter } from 'next/navigation';
import { accessKeysAPI, MCP_URL, projectsAPI, repositoriesAPI, type AccessKey } from '../../api-client';
import { userErrorMessage } from '../../lib/apiError';
import { timeAgo } from '../../lib/time';
import { toast } from '../../lib/toast';
import { DeleteDialog } from '../../components/DeleteDialog';
import { LoadingScreen } from '../../components/LoadingScreen';
import { MenuButton } from '../../components/MenuButton';
import { Sidebar } from '../../components/Sidebar';

const EDITORS: Record<'Claude Code' | 'Cursor', { where: string; setup: (key: string) => string }> = {
  'Claude Code': {
    where: 'Run this in a terminal. It works in all your projects.',
    setup: (key: string) => `claude mcp add --transport http --scope user adra-ai ${MCP_URL} --header "Authorization: Bearer ${key}"`,
  },
  Cursor: {
    where: 'Add this to the file .cursor/mcp.json in your home folder.',
    setup: (key: string) => JSON.stringify({ mcpServers: { 'adra-ai': { url: MCP_URL, headers: { Authorization: `Bearer ${key}` } } } }, null, 2),
  },
};
const APPS = ['Claude Code', 'Cursor', 'Claude app'] as const;
type App = typeof APPS[number];

/** The Claude app has no file or command to copy: a connector is added on a screen (claude.com/docs/connectors/custom/add-unlisted). */
function ClaudeAppSteps() {
  return (
    <>
      <p className="mt-3 text-sm leading-relaxed text-fg-secondary">
        Add it once and it works in the Claude app on your computer and phone, and on claude.ai. For the Code tab of the desktop
        app, use the Claude Code setup instead.
      </p>
      <ol className="mt-4 pl-5 space-y-3 list-decimal text-sm leading-relaxed text-fg">
        <li>
          Open{' '}
          <a href="https://claude.ai/customize/connectors" target="_blank" rel="noreferrer" className="text-accent underline">Connectors in Claude</a>,
          signed in to the same account as the app.
        </li>
        <li>Click <b>Add</b>, then <b>Add custom connector</b>.</li>
        <li>
          Enter this address, with the name Adra-AI, and continue.
          <div className="mt-2 flex items-center gap-3">
            <div className="flex-1 min-w-0"><CodeBox text={MCP_URL} /></div>
            <CopyButton text={MCP_URL} label="Copy" />
          </div>
        </li>
        <li>
          For the sign-in, choose <b>API key</b> and paste your key from above. If it asks how to send the key, choose{' '}
          <b>Authorization: Bearer</b>.
          <p className="mt-1 text-fg-secondary">
            No API key choice? Choose <b>No sign-in</b>, open <b>Request headers</b>, pick <b>authorization</b> and paste the key there.
          </p>
        </li>
        <li>Click <b>Add</b>, and <b>Connect</b> if it shows. Then start a new chat.</li>
      </ol>
      <p className="mt-4 text-sm leading-relaxed text-warning">
        Claude keeps the key in the account you add it to. On a Team or Enterprise plan the whole organization would share it, and
        everyone could read your repositories, so use this only with a personal plan.
      </p>
    </>
  );
}

function CopyButton({ text, label }: { text: string; label: string }) {
  const [copied, setCopied] = useState(false);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      toast('Your browser blocked copying. Select the text and copy it yourself.');
    }
  };
  return <button type="button" onClick={copy} className="btn-soft shrink-0">{copied ? 'Copied' : label}</button>;
}

function CodeBox({ text }: { text: string }) {
  return (
    <pre className="px-4 py-3 rounded-xl text-xs leading-relaxed whitespace-pre-wrap break-all select-all"
      style={{ background: 'var(--code-bg)', color: 'var(--code-fg)', border: '1px solid var(--border)' }}>{text}</pre>
  );
}

export default function ConnectPage() {
  const router = useRouter();
  const [keys, setKeys] = useState<AccessKey[] | null>(null);
  const [failed, setFailed] = useState(false);
  const [projects, setProjects] = useState<any[]>([]);
  const [repositories, setRepositories] = useState<any[]>([]);
  const [name, setName] = useState('');
  const [creating, setCreating] = useState(false);
  const [newKey, setNewKey] = useState<{ id: string; key: string } | null>(null);
  const [deleting, setDeleting] = useState<AccessKey | null>(null);
  const [editor, setEditor] = useState<App>('Claude Code');

  const loadKeys = useCallback(() => {
    setFailed(false);
    accessKeysAPI.list().then(setKeys).catch(() => setFailed(true));
  }, []);
  const loadSidebar = useCallback(() => {
    projectsAPI.listProjects().then(setProjects).catch(console.error);
    repositoriesAPI.listRepositories().then(setRepositories).catch(console.error);
  }, []);

  useEffect(() => {
    if (!localStorage.getItem('token')) { router.push('/'); return; }
    loadKeys();
    loadSidebar();
  }, [router, loadKeys, loadSidebar]);

  const create = async (e: FormEvent) => {
    e.preventDefault();
    setCreating(true);
    try {
      const { key, ...details } = await accessKeysAPI.create(name);
      setNewKey({ id: details.id, key });
      setKeys(current => [details, ...(current ?? [])]);
      setName('');
    } catch (error) {
      toast(userErrorMessage(error, 'The key could not be made. Please try again.'));
    } finally {
      setCreating(false);
    }
  };

  const remove = async (key: AccessKey) => {
    setDeleting(null);
    try {
      await accessKeysAPI.remove(key.id);
      setKeys(current => (current ?? []).filter(k => k.id !== key.id));
      if (newKey?.id === key.id) setNewKey(null);
    } catch (error) {
      toast(userErrorMessage(error, 'The key could not be deleted. Please try again.'));
    }
  };

  if (!keys && !failed) return <LoadingScreen label="Loading your keys…" />;

  return (
    <div className="min-h-screen flex" style={{ background: 'var(--bg-base)' }}>
      <Sidebar projects={projects} repositories={repositories} onListChange={loadSidebar} />

      <main className="beside-sidebar flex-1 min-w-0">
        <MenuButton className="mt-3 ml-3" />
        <div className="w-full max-w-3xl mx-auto px-4 sm:px-6 pt-12 pb-16">
          <h1 className="text-2xl sm:text-3xl font-bold tracking-tight text-fg">Connect your editor</h1>
          <p className="mt-3 text-sm leading-relaxed text-fg-secondary">
            Let the AI in Claude Code, Cursor or the Claude app search and read the repositories you have on Adra-AI. It can&apos;t change them.
          </p>
          <p className="mt-2 text-sm leading-relaxed text-fg-secondary">
            It reads the copy Adra-AI made when you added the repository, plus edits you made here. For newer code, delete the
            repository (its chats go too) and add it again.
          </p>

          <section className="mt-10">
            <h2 className="text-base font-semibold text-fg">Access keys</h2>
            <p className="mt-1 text-sm text-fg-secondary">
              Anyone with a key can read your repositories, so keep it private. A key works for 90 days.
            </p>

            <form onSubmit={create} className="mt-4 flex gap-3">
              <input
                value={name} onChange={e => setName(e.target.value)} maxLength={60} required
                aria-label="Name of the key" placeholder="Name it, for example: Work laptop" className="input-field"
              />
              <button type="submit" disabled={creating || !name.trim()} className="btn-primary shrink-0">
                {creating ? 'Creating…' : 'Create key'}
              </button>
            </form>

            {newKey && (
              <div className="card p-4 mt-4" role="status">
                <div className="flex items-center justify-between gap-4 mb-3">
                  <p className="text-sm font-medium text-fg">Copy your key now. It won&apos;t be shown again.</p>
                  <CopyButton text={newKey.key} label="Copy key" />
                </div>
                <CodeBox text={newKey.key} />
              </div>
            )}

            {failed && (
              <div className="card p-4 mt-4 flex items-center justify-between gap-4 text-sm text-fg-secondary">
                Your keys could not be loaded.
                <button onClick={loadKeys} className="btn-soft">Try again</button>
              </div>
            )}

            {keys && keys.length > 0 && (
              <ul className="mt-4">
                {keys.map(key => (
                  <li key={key.id} className="flex items-center gap-4 py-3 text-sm border-b border-line last:border-b-0">
                    <div className="flex-1 min-w-0">
                      <p className="truncate text-fg">{key.name} <span className="text-fg-muted">ends in {key.hint}</span></p>
                      <p className="mt-0.5 text-xs text-fg-secondary">
                        {key.last_used_at ? `Last used ${timeAgo(key.last_used_at)}` : 'Never used'},{' '}
                        <span className={key.expired ? 'text-danger' : ''}>
                          {key.expired ? 'expired' : 'works until'} {new Date(key.expires_at).toLocaleDateString()}
                        </span>
                      </p>
                    </div>
                    <button type="button" onClick={() => setDeleting(key)} className="btn-danger px-3 py-1.5 text-xs" aria-label={`Delete ${key.name}`}>
                      Delete
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </section>

          <section className="mt-12">
            <div className="flex items-center justify-between gap-4">
              <h2 className="text-base font-semibold text-fg">Add it to your editor or app</h2>
              <div className="flex rounded-lg p-0.5" style={{ background: 'var(--bg-active)' }}>
                {APPS.map(option => (
                  <button
                    key={option} type="button" onClick={() => setEditor(option)} aria-pressed={editor === option}
                    className="px-2.5 py-1 rounded-md text-xs font-medium transition-colors"
                    style={editor === option
                      ? { background: 'var(--bg-surface)', color: 'var(--text-primary)', boxShadow: 'var(--shadow-sm)' }
                      : { color: 'var(--text-secondary)' }}
                  >
                    {option}
                  </button>
                ))}
              </div>
            </div>
            {editor === 'Claude app' ? <ClaudeAppSteps /> : (
              <>
                <div className="mt-3 mb-3 flex items-center justify-between gap-4">
                  <p className="text-sm text-fg-secondary">
                    {EDITORS[editor].where}{!newKey && ' Put your key where it says YOUR_KEY.'}
                  </p>
                  <CopyButton text={EDITORS[editor].setup(newKey?.key ?? 'YOUR_KEY')} label="Copy" />
                </div>
                <CodeBox text={EDITORS[editor].setup(newKey?.key ?? 'YOUR_KEY')} />
              </>
            )}
          </section>

          <section className="mt-12">
            <h2 className="text-base font-semibold text-fg">Try it</h2>
            <p className="mt-1 text-sm leading-relaxed text-fg-secondary">
              Ask it: &ldquo;Use adra-ai to explain how my repository works.&rdquo; Claude Code also gets two guides you can
              run: <code>/adra-ai:explain-repository</code> and <code>/adra-ai:check-change-impact</code>.
            </p>
            <p className="mt-3 text-sm leading-relaxed text-fg-secondary">
              Reading files and finding exact text have no daily limit. Searching by meaning works 30 times a day.
            </p>
          </section>
        </div>
      </main>

      {deleting && (
        <DeleteDialog title={`Delete ${deleting.name}`} onDelete={() => remove(deleting)} onClose={() => setDeleting(null)}>
          Everything that uses this key loses access to your repositories at once.
        </DeleteDialog>
      )}
    </div>
  );
}
