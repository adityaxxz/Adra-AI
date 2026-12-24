// A message typed on a project's page, on its way to the chat about that project's code. The repository page sends it
// once the code is indexed; sessionStorage, so a reload meanwhile doesn't lose it.
export interface FirstMessage { repositoryId: string; text: string; mode: 'ask' | 'editor' }

const KEY = 'adra_first_message';

export function leaveFirstMessage(message: FirstMessage): void {
  sessionStorage.setItem(KEY, JSON.stringify(message));
}

export function firstMessageFor(repositoryId: string): FirstMessage | null {
  try {
    const message: FirstMessage | null = JSON.parse(sessionStorage.getItem(KEY) || 'null');
    return message?.repositoryId === repositoryId ? message : null;
  } catch {
    return null;
  }
}

export function clearFirstMessage(): void {
  sessionStorage.removeItem(KEY);
}
