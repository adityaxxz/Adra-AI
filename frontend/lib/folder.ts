import { UserError } from './apiError';

export interface FolderFile { path: string; file: File }   // path starts with the folder's own name, as the backend expects
export interface Folder { name: string; files: FolderFile[] }

// Not worth sending: never indexed, and left out of downloads (backend/repo_zip.py SKIP_DIRS)
const SKIP_DIRS = new Set(['.git', '.venv', 'venv', '__pycache__', 'node_modules', '.next']);
// Same limits as the backend (MAX_UPLOAD_* in backend/main.py), checked first so a huge folder is refused at once
export const MAX_UPLOAD_FILES = 1000;
export const MAX_UPLOAD_MB = 25;

function checked(name: string, files: FolderFile[]): Folder {
  if (!files.length) throw new UserError('This folder has no files to add.');
  const megabytes = files.reduce((sum, { file }) => sum + file.size, 0) / 1024 ** 2;
  if (files.length > MAX_UPLOAD_FILES || megabytes > MAX_UPLOAD_MB) {
    throw new UserError(
      `This folder is too large: ${files.length > MAX_UPLOAD_FILES ? `more than ${MAX_UPLOAD_FILES.toLocaleString()} files` : `${megabytes.toFixed(1)} MB`}. `
      + `The limit is ${MAX_UPLOAD_FILES.toLocaleString()} files and ${MAX_UPLOAD_MB} MB.`
    );
  }
  return { name, files };
}

/** The folder picked in a file dialog (an input with `webkitdirectory`). */
export function pickedFolder(list: File[]): Folder {
  const files = list.map(file => ({ path: file.webkitRelativePath, file }));
  return checked(files[0]?.path.split('/')[0] ?? '', files.filter(({ path }) => !path.split('/').some(part => SKIP_DIRS.has(part))));
}

async function readInto(files: FolderFile[], folder: FileSystemDirectoryEntry, path: string): Promise<void> {
  const reader = folder.createReader();
  while (files.length <= MAX_UPLOAD_FILES) {   // one over is enough to refuse it
    const entries = await new Promise<FileSystemEntry[]>((resolve, reject) => reader.readEntries(resolve, reject));
    if (!entries.length) return;   // it hands out about 100 at a time, then an empty list
    for (const entry of entries) {
      if (entry.isDirectory) {
        if (!SKIP_DIRS.has(entry.name)) await readInto(files, entry as FileSystemDirectoryEntry, `${path}/${entry.name}`);
      } else {
        const file = await new Promise<File>((resolve, reject) => (entry as FileSystemFileEntry).file(resolve, reject));
        files.push({ path: `${path}/${entry.name}`, file });
      }
    }
  }
}

/** The folder dropped on the page. Call it straight from the drop event: the browser clears the data right after. */
export async function droppedFolder(data: DataTransfer): Promise<Folder> {
  const entries = Array.from(data.items).map(item => item.webkitGetAsEntry());
  const [folder] = entries;
  if (entries.length !== 1 || !folder?.isDirectory) throw new UserError('Drop one folder, not separate files.');
  const files: FolderFile[] = [];
  await readInto(files, folder as FileSystemDirectoryEntry, folder.name);
  return checked(folder.name, files);
}
