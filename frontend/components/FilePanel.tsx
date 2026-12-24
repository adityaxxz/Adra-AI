'use client';

import { useEffect, useRef, useState } from 'react';
import dynamic from 'next/dynamic';
import { ProjectDirectoryViewer } from './ProjectDirectoryViewer';
import { languageOf } from '../lib/fileLanguage';
import { defineEditorThemes, editorTheme } from '../lib/editorTheme';
import { useTheme } from '../lib/theme';
import { useEscape } from '../lib/useEscape';
import { toast } from '../lib/toast';

const Editor = dynamic(() => import('@monaco-editor/react').then(m => m.Editor), {
  ssr: false,
  loading: () => <p className="p-4 text-xs text-fg-muted">Opening file…</p>,
});

const WIDTH_KEY = 'adra_file_panel_width';
const MIN_WIDTH = 300;
const DEFAULT_WIDTH = 460;

interface FilePanelProps {
  files: Record<string, string | null>;
  /** The file being shown, or null for the list. */
  openFile: string | null;
  onOpenFile: (path: string | null) => void;
  onClose: () => void;
}

/** A repository's files beside the chat: the list, or one file. Drag its left edge to resize it. */
export function FilePanel({ files, openFile, onOpenFile, onClose }: FilePanelProps) {
  const theme = useTheme();
  const [search, setSearch] = useState('');
  const [width, setWidth] = useState(DEFAULT_WIDTH);
  const panelRef = useRef<HTMLElement>(null);

  useEffect(() => {
    const saved = Number(localStorage.getItem(WIDTH_KEY));
    if (saved >= MIN_WIDTH) setWidth(saved);
  }, []);

  useEscape(true, () => (openFile ? onOpenFile(null) : onClose()));

  const resize = (next: number) => {
    const clamped = Math.round(Math.min(Math.max(next, MIN_WIDTH), window.innerWidth * 0.6));
    setWidth(clamped);
    localStorage.setItem(WIDTH_KEY, String(clamped));
  };

  const startDrag = (e: React.PointerEvent) => {
    e.preventDefault();
    const right = panelRef.current!.getBoundingClientRect().right;
    const move = (ev: PointerEvent) => resize(right - ev.clientX);
    const stop = () => {
      window.removeEventListener('pointermove', move);
      window.removeEventListener('pointerup', stop);
      document.body.style.userSelect = '';
    };
    document.body.style.userSelect = 'none';
    window.addEventListener('pointermove', move);
    window.addEventListener('pointerup', stop);
  };

  const content = openFile === null ? undefined : files[openFile];
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(content ?? '');
      toast('File copied', 'success');
    } catch {
      toast('Could not copy the file. Please try again.');
    }
  };

  return (
    <aside ref={panelRef} className="file-panel" style={{ width }} aria-label="Files">
      <div
        role="separator" aria-orientation="vertical" aria-label="Resize the file panel" tabIndex={0}
        className="file-panel-handle"
        onPointerDown={startDrag}
        onKeyDown={e => {
          if (e.key === 'ArrowLeft') resize(width + 24);
          if (e.key === 'ArrowRight') resize(width - 24);
        }}
      />

      <div className="shrink-0 h-12 flex items-center gap-1 pl-4 pr-2 border-b border-line">
        {openFile === null ? (
          <h2 className="flex-1 text-sm font-semibold">
            Files <span className="font-normal text-fg-muted">{Object.keys(files).length}</span>
          </h2>
        ) : (
          <>
            <button onClick={() => onOpenFile(null)} className="btn-ghost !px-2 !py-1.5 -ml-2" aria-label="Back to all files" title="Back to all files">
              <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M15 19l-7-7 7-7" />
              </svg>
            </button>
            <h2 className="flex-1 min-w-0 truncate font-mono !text-xs !font-medium" title={openFile}>{openFile}</h2>
            {content != null && <button onClick={copy} className="btn-ghost !px-2.5 !py-1.5 !text-xs">Copy</button>}
          </>
        )}
        <button onClick={onClose} className="btn-ghost !px-2 !py-1.5" aria-label="Close files" title="Close (Esc)">
          <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M6 18L18 6M6 6l12 12" />
          </svg>
        </button>
      </div>

      {openFile === null ? (
        <>
          <div className="shrink-0 p-3">
            <input
              type="search" value={search} onChange={e => setSearch(e.target.value)}
              placeholder="Find a file" aria-label="Find a file" className="input-field !py-2 !text-sm"
            />
          </div>
          <nav className="flex-1 overflow-y-auto px-2 pb-4">
            <ProjectDirectoryViewer files={files} filter={search} onFileClick={path => onOpenFile(path)} />
          </nav>
        </>
      ) : content == null ? (
        <p className="p-4 text-sm text-fg-secondary">
          {openFile in files ? 'This file can’t be shown as text.' : 'This file is no longer in the repository.'}
        </p>
      ) : (
        <div className="flex-1 min-h-0">
          <Editor
            path={openFile}
            language={languageOf(openFile)}
            value={content}
            theme={editorTheme(theme)} beforeMount={defineEditorThemes}
            options={{
              readOnly: true, domReadOnly: true, minimap: { enabled: false }, fontSize: 12.5, lineNumbersMinChars: 3,
              scrollBeyondLastLine: false, wordWrap: 'on', automaticLayout: true, padding: { top: 10 }, renderLineHighlight: 'none',
            }}
          />
        </div>
      )}
    </aside>
  );
}
