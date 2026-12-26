'use client';

import { useEffect, useState } from 'react';
import { accountAPI, projectsAPI } from '../api-client';
import { userErrorMessage } from '../lib/apiError';
import { toast } from '../lib/toast';
import { DeleteDialog } from './DeleteDialog';

/** Asks before deleting a project, and deletes it. Says so if the user can't create another one afterwards. */
export function DeleteProjectDialog({ project, onDeleted, onClose }: {
  project: { id: string; name: string };
  onDeleted: () => void;
  onClose: () => void;
}) {
  const [lastProject, setLastProject] = useState<boolean | null>(null);   // null: not known yet
  useEffect(() => {
    accountAPI.getLimits().then(limits => setLastProject(!limits.can_create_project)).catch(() => setLastProject(false));
  }, []);

  const deleteIt = async () => {
    try {
      await projectsAPI.deleteProject(project.id);
      onDeleted();
    } catch (error) {
      console.error('Failed to delete project:', error);
      toast(userErrorMessage(error, 'Failed to delete project. Please try again.'));
      onClose();
    }
  };

  if (lastProject === null) return null;
  return (
    <DeleteDialog title={`Delete ${project.name}`} onDelete={deleteIt} onClose={onClose}>
      This deletes the project and all its generated files.{lastProject && ' You will not be able to create another one.'}
    </DeleteDialog>
  );
}
