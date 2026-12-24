'use client';

import { useMemo, useState, type JSX } from 'react';

interface ProjectDirectoryViewerProps {
  files: Record<string, string | null>;
  onFileClick?: (filePath: string, content: string | null) => void;
  /** The open file, highlighted in the tree. */
  selected?: string | null;
  /** Show only files whose path contains this. */
  filter?: string;
}

interface Folder { folders: Map<string, Folder>; files: string[]; }

function buildTree(paths: string[]): Folder {
  const root: Folder = { folders: new Map(), files: [] };
  for (const path of paths) {
    const parts = path.split('/').filter(Boolean);
    let folder = root;
    for (const part of parts.slice(0, -1)) {
      if (!folder.folders.has(part)) folder.folders.set(part, { folders: new Map(), files: [] });
      folder = folder.folders.get(part)!;
    }
    folder.files.push(path);
  }
  return root;
}

const byName = (a: string, b: string) => a.localeCompare(b, undefined, { numeric: true, sensitivity: 'base' });

/** A repository's or project's files as a tree: folders first, each level sorted by name. */
export function ProjectDirectoryViewer({ files, onFileClick, selected, filter = '' }: ProjectDirectoryViewerProps) {
  const [toggled, setToggled] = useState<Record<string, boolean>>({});
  const query = filter.trim().toLowerCase();
  const tree = useMemo(
    () => buildTree(Object.keys(files).filter(path => path.toLowerCase().includes(query))),
    [files, query],
  );

  const row = 'w-full flex items-center gap-2 py-1 pr-2 rounded-md text-left text-[13px] transition-colors hover:bg-subtle hover:text-fg';

  const render = (folder: Folder, prefix: string, depth: number): JSX.Element[] => [
    ...Array.from(folder.folders.keys()).sort(byName).map(name => {
      const path = prefix + name;
      // While searching everything is open. Otherwise the folders around the open file are, unless closed by hand.
      const open = !!query || (toggled[path] ?? !!selected?.startsWith(`${path}/`));
      return (
        <li key={path}>
          <button
            type="button"
            className={`${row} text-fg-secondary`}
            style={{ paddingLeft: depth * 14 + 6 }}
            aria-expanded={open}
            onClick={() => setToggled(t => ({ ...t, [path]: !open }))}
          >
            <svg className={`w-3 h-3 shrink-0 text-fg-muted transition-transform ${open ? 'rotate-90' : ''}`} fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2.5} d="M9 5l7 7-7 7" />
            </svg>
            <span className="truncate font-medium">{name}</span>
          </button>
          {open && <ul>{render(folder.folders.get(name)!, `${path}/`, depth + 1)}</ul>}
        </li>
      );
    }),
    ...folder.files.sort(byName).map(path => (
      <li key={path}>
        <button
          type="button"
          className={`${row} ${path === selected ? 'bg-accent-soft text-accent' : 'text-fg-secondary'}`}
          style={{ paddingLeft: depth * 14 + 26 }}
          aria-current={path === selected || undefined}
          title={path}
          onClick={() => onFileClick?.(path, files[path])}
        >
          <span className="truncate">{path.split('/').pop()}</span>
        </button>
      </li>
    )),
  ];

  if (!tree.files.length && !tree.folders.size) {
    return (
      <p className="px-2 py-6 text-center text-sm text-fg-muted">
        {query ? `No file matches “${filter.trim()}”.` : 'No files here yet.'}
      </p>
    );
  }
  return <ul>{render(tree, '', 0)}</ul>;
}
