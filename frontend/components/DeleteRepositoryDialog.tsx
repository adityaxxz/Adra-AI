'use client';

import { repositoriesAPI } from '../api-client';
import { userErrorMessage } from '../lib/apiError';
import { toast } from '../lib/toast';
import { DeleteDialog } from './DeleteDialog';

/** Asks before deleting a repository, and deletes it. */
export function DeleteRepositoryDialog({ repository, onDeleted, onClose }: {
  repository: { id: string; name: string };
  onDeleted: () => void;
  onClose: () => void;
}) {
  const deleteIt = async () => {
    try {
      await repositoriesAPI.deleteRepository(repository.id);
      onDeleted();
    } catch (error) {
      console.error('Failed to delete repository:', error);
      toast(userErrorMessage(error, 'Failed to delete repository. Please try again.'));
      onClose();
    }
  };

  return (
    <DeleteDialog title={`Delete ${repository.name}`} onDelete={deleteIt} onClose={onClose}>
      This deletes the repository here, with its index, files and chats. Nothing changes on GitHub.
    </DeleteDialog>
  );
}
