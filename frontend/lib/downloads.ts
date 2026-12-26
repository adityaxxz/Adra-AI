import { projectsAPI, repositoriesAPI } from '../api-client';
import { saveBlob, zipName } from './downloadBlob';
import { toast } from './toast';

/** Download a project's files as a ZIP. Says so in a message if it fails. */
export async function downloadProject(project: { id: string; name: string }): Promise<void> {
  try {
    saveBlob(await projectsAPI.downloadProject(project.id), zipName(project.name, '-project'));
  } catch (error) {
    console.error(error);
    toast('Failed to download project.');
  }
}

/** Download a repository as a ZIP. Says so in a message if it fails, or if large files may be missing from it. */
export async function downloadRepository(repository: { id: string; name: string; not_saved?: string[] }): Promise<void> {
  try {
    saveBlob(await repositoriesAPI.downloadRepository(repository.id), zipName(repository.name));
    // The sidebar's list doesn't say which files were too large to keep
    const large = repository.not_saved ?? (await repositoriesAPI.getRepository(repository.id).catch(() => null))?.not_saved ?? [];
    if (large.length) {
      toast(`${large.length === 1 ? 'This file is' : `${large.length} files are`} too large to store and may be missing from the ZIP: `
        + large.slice(0, 3).join(', ') + (large.length > 3 ? ', …' : ''));
    }
  } catch (error: any) {
    console.error(error);
    toast(error?.response?.status === 413 ? 'This repository is too large to download as a ZIP.' : 'Failed to download repository.');
  }
}
