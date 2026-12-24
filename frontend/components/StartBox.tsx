'use client';

import { useEffect, useRef, useState } from 'react';
import { useRouter } from 'next/navigation';
import { projectsAPI, repositoriesAPI, type MyLimits } from '../api-client';
import { UserError, userErrorMessage } from '../lib/apiError';
import { MAX_UPLOAD_FILES, MAX_UPLOAD_MB, droppedFolder, pickedFolder, type Folder } from '../lib/folder';
import { nameFromPrompt, parseGitHubLink } from '../lib/startInput';
import { timeUntil } from '../lib/time';

const MAX_PROMPT_CHARS = 8000;   // the backend's limit (backend/guardrails.py)

const NO_PROJECT = 'You have used the one project your account can create.';
const NO_GITHUB = 'You have added the one GitHub repository your account allows. Delete it to add another.';
const NO_UPLOAD = 'You have uploaded the one folder your account allows. Delete it to upload another.';

function GitHubIcon() {
  return (
    <svg className="w-4 h-4 shrink-0" fill="currentColor" viewBox="0 0 24 24" aria-hidden="true">
      <path d="M12 0c-6.626 0-12 5.373-12 12 0 5.302 3.438 9.8 8.207 11.387.599.111.793-.261.793-.577v-2.234c-3.338.726-4.033-1.416-4.033-1.416-.546-1.387-1.333-1.756-1.333-1.756-1.089-.745.083-.729.083-.729 1.205.084 1.839 1.237 1.839 1.237 1.07 1.834 2.807 1.304 3.492.997.107-.775.418-1.305.762-1.604-2.665-.305-5.467-1.334-5.467-5.931 0-1.311.469-2.381 1.236-3.221-.124-.303-.535-1.524.117-3.176 0 0 1.008-.322 3.301 1.23.957-.266 1.983-.399 3.003-.404 1.02.005 2.047.138 3.006.404 2.291-1.552 3.297-1.23 3.297-1.23.653 1.653.242 2.874.118 3.176.77.84 1.235 1.911 1.235 3.221 0 4.609-2.807 5.624-5.479 5.921.43.372.823 1.102.823 2.222v3.293c0 .319.192.694.801.576 4.765-1.589 8.199-6.086 8.199-11.386 0-6.627-5.373-12-12-12z" />
    </svg>
  );
}

function FolderIcon({ className = 'w-4 h-4' }) {
  return (
    <svg className={`${className} shrink-0`} fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.75}
        d="M3 7v10a2 2 0 002 2h14a2 2 0 002-2V9a2 2 0 00-2-2h-6l-2-2H5a2 2 0 00-2 2z" />
    </svg>
  );
}

/** The dashboard's one box: describe an app to build it, or paste a GitHub link or drop a folder to work on that code.
 *  Whatever is started opens by itself; a repository then starts indexing. */
export function StartBox({ limits }: { limits: MyLimits | null }) {
  const router = useRouter();
  const canBuild = limits?.can_create_project ?? true;
  const canAddGitHub = limits?.can_add_github ?? true;
  const canUpload = limits?.can_upload_folder ?? true;
  const blockedUntil = limits?.requests.blocked_until;

  const [text, setText] = useState('');
  const [linkChosen, setLinkChosen] = useState(false);          // "GitHub repo" was pressed: the box takes a link
  const [busy, setBusy] = useState<string | null>(null);        // what is happening, while it is
  const [error, setError] = useState<string | null>(null);
  const [dragging, setDragging] = useState(false);
  const boxRef = useRef<HTMLTextAreaElement>(null);
  const pickerRef = useRef<HTMLInputElement>(null);

  const wantsLink = linkChosen || !canBuild;
  const repo = parseGitHubLink(text, wantsLink);
  const adding = wantsLink || !!repo;                           // else what is typed is an app to build
  const ready = !!text.trim() && !busy && (adding || !blockedUntil);

  const start = async (status: string, request: () => Promise<string>, failure: string) => {
    setError(null);
    setBusy(status);
    try {
      router.push(await request());
    } catch (e) {
      console.error(e);
      setError(userErrorMessage(e, failure));
      setBusy(null);
    }
  };

  const submit = (e?: React.FormEvent) => {
    e?.preventDefault();
    if (!ready) return;
    if (!adding) {
      start('Starting…', async () => {
        const project = await projectsAPI.createProject({ name: nameFromPrompt(text), prompt: text.trim() });
        return `/projects/${project.id}?start=1`;   // the project page reads ?start=1 once and starts generating
      }, 'Could not create the project. Please try again.');
    } else if (!repo) {
      setError('Paste a GitHub link, like github.com/username/repository.');
    } else if (!canAddGitHub) {
      setError(NO_GITHUB);
    } else {
      start(`Adding ${repo.name}…`, async () => {
        const { id } = await repositoriesAPI.createRepository({
          name: repo.name, url: `https://github.com/${repo.owner}/${repo.name}`, provider: 'github',
        });
        return `/repositories/${id}`;
      }, 'Could not add the repository. Please try again.');
    }
  };

  const upload = (read: () => Folder | Promise<Folder>) => start('Reading the folder…', async () => {
    if (!canUpload) throw new UserError(NO_UPLOAD);
    const folder = await read();
    const label = `${folder.name} (${folder.files.length.toLocaleString()} file${folder.files.length === 1 ? '' : 's'})`;
    setBusy(`Uploading ${label}…`);
    const { repository_id } = await repositoriesAPI.uploadFolder(folder.files, folder.name, percent => {
      setBusy(percent < 100 ? `Uploading ${label}, ${percent}%` : `Saving ${label}…`);
    });
    return `/repositories/${repository_id}`;
  }, 'Could not upload the folder. Please try again.');

  // A folder can be dropped anywhere on the page. Anything else dropped is ignored; the browser would leave the page.
  const dropRef = useRef<(data: DataTransfer) => void>(() => {});
  dropRef.current = data => { if (!busy) upload(() => droppedFolder(data)); };
  useEffect(() => {
    let depth = 0;   // enter and leave also fire for every element inside the page
    const isFiles = (e: DragEvent) => !!e.dataTransfer?.types.includes('Files');
    const enter = (e: DragEvent) => { if (isFiles(e)) { depth += 1; setDragging(true); } };
    const leave = (e: DragEvent) => { if (isFiles(e)) { depth -= 1; if (depth <= 0) { depth = 0; setDragging(false); } } };
    const over = (e: DragEvent) => { if (isFiles(e)) e.preventDefault(); };
    const drop = (e: DragEvent) => {
      if (!isFiles(e)) return;
      e.preventDefault();
      depth = 0;
      setDragging(false);
      dropRef.current(e.dataTransfer!);
    };
    window.addEventListener('dragenter', enter);
    window.addEventListener('dragleave', leave);
    window.addEventListener('dragover', over);
    window.addEventListener('drop', drop);
    return () => {
      window.removeEventListener('dragenter', enter);
      window.removeEventListener('dragleave', leave);
      window.removeEventListener('dragover', over);
      window.removeEventListener('drop', drop);
    };
  }, []);

  const chooseLink = () => {
    setLinkChosen(chosen => !chosen);
    setError(null);
    boxRef.current?.focus();
  };

  if (!canBuild && !canAddGitHub && !canUpload) {
    return (
      <p className="text-sm leading-relaxed text-center text-fg-secondary">
        You have used the project, GitHub repository and uploaded folder your account can have.
        Delete a repository to add another one.
      </p>
    );
  }

  const hint: { text: string; dropping?: boolean } = !adding && blockedUntil
    ? { text: `You can build again ${timeUntil(blockedUntil)}. ${canAddGitHub || canUpload ? 'You can still add a repository.' : ''}` }
    : !canBuild ? { text: `${NO_PROJECT} You can still add ${canAddGitHub && canUpload ? 'code from GitHub or a folder' : canAddGitHub ? 'a GitHub repository' : 'a folder'}.` }
    : { text: canUpload ? 'You can also drop a folder anywhere on this page' : '', dropping: true };

  return (
    <div>
      <form onSubmit={submit} className="start-box" aria-busy={!!busy}>
        <label htmlFor="start-input" className="sr-only">
          {wantsLink ? 'GitHub link' : 'Describe an app to build, or paste a GitHub link'}
        </label>
        <textarea
          id="start-input"
          ref={boxRef}
          value={text}
          onChange={e => { setText(e.target.value); setError(null); }}
          onKeyDown={e => {
            // A link is one line, so Enter adds it; a description can have several.
            if (e.key === 'Enter' && !e.nativeEvent.isComposing && (adding || e.ctrlKey || e.metaKey)) { e.preventDefault(); submit(); }
          }}
          disabled={!!busy}
          maxLength={MAX_PROMPT_CHARS}
          rows={4}
          placeholder={wantsLink ? 'Paste a public GitHub link, like github.com/username/repository' : 'Describe an app to build, or paste a GitHub link'}
          className="block w-full resize-none bg-transparent px-5 pt-5 pb-2 text-base leading-relaxed text-fg outline-none"
        />
        <div className="flex flex-wrap items-center gap-2 p-3">
          {repo ? (
            <p className="flex items-center gap-2 min-w-0 px-2 text-sm text-fg">
              <GitHubIcon /> <span className="truncate font-semibold">{repo.owner}/{repo.name}</span>
            </p>
          ) : (
            <>
              <button
                type="button" onClick={chooseLink} disabled={!!busy || !canAddGitHub} aria-pressed={wantsLink && canAddGitHub}
                title={canAddGitHub ? 'Add a public repository, up to 50 MB' : NO_GITHUB} className="start-option"
              >
                <GitHubIcon /> <span>GitHub<span className="wide-only"> repo</span></span>
              </button>
              <button
                type="button" id="folder-upload-btn" onClick={() => pickerRef.current?.click()} disabled={!!busy || !canUpload}
                title={canUpload ? `Up to ${MAX_UPLOAD_FILES.toLocaleString()} files and ${MAX_UPLOAD_MB} MB` : NO_UPLOAD} className="start-option"
              >
                <FolderIcon /> <span><span className="wide-only">Upload folder</span><span className="narrow-only">Folder</span></span>
              </button>
            </>
          )}
          <button type="submit" disabled={!ready} className="btn-primary ml-auto !px-5 !py-2" id="start-submit">
            {adding ? 'Add repository' : 'Build it'}
          </button>
        </div>
      </form>

      <p role="status" className={`mt-3 min-h-[1.25rem] text-center text-[13px] ${error ? 'text-danger' : busy ? 'text-fg' : 'text-fg-muted'}`}>
        {error ?? busy ?? <span className={hint.dropping ? 'only-with-mouse' : ''}>{hint.text}</span>}
      </p>

      <input
        ref={pickerRef} type="file" multiple hidden
        {...({ webkitdirectory: '' } as object)}
        onChange={e => {
          const files = Array.from(e.target.files ?? []);
          e.target.value = '';   // so the same folder can be chosen again
          if (files.length) upload(() => pickedFolder(files));
        }}
      />

      {dragging && !busy && (
        <div className="drop-overlay">
          <FolderIcon className="w-10 h-10 mb-4 text-accent" />
          <p className="font-heading text-2xl font-bold text-fg">{canUpload ? 'Drop the folder to add it' : 'No more folders can be added'}</p>
          <p className="mt-2 text-sm text-fg-secondary">
            {canUpload ? `Up to ${MAX_UPLOAD_FILES.toLocaleString()} files and ${MAX_UPLOAD_MB} MB` : NO_UPLOAD}
          </p>
        </div>
      )}
    </div>
  );
}
