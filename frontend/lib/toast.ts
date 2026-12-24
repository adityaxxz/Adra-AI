// Short messages in the corner of the page. <Toaster /> in app/layout.tsx shows them.
export interface Toast { id: number; message: string; kind: 'error' | 'success'; }

const VISIBLE_MS = { error: 7000, success: 3000 };
let toasts: Toast[] = [];
let nextId = 1;
const listeners = new Set<(toasts: Toast[]) => void>();

function update(next: Toast[]) {
  toasts = next;
  listeners.forEach(listener => listener(toasts));
}

export function dismissToast(id: number) {
  update(toasts.filter(t => t.id !== id));
}

export function toast(message: string, kind: Toast['kind'] = 'error') {
  const id = nextId++;
  update([...toasts.filter(t => t.message !== message), { id, message, kind }]);
  setTimeout(() => dismissToast(id), VISIBLE_MS[kind]);
}

export function onToasts(listener: (toasts: Toast[]) => void): () => void {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}
