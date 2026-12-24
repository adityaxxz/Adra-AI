import { useEffect, useState } from 'react';

// On a narrow screen the sidebar is a drawer. The button that opens it is in each page's header, away from the sidebar.
const listeners = new Set<(open: boolean) => void>();
let isOpen = false;

export function setSidebarOpen(open: boolean): void {
  isOpen = open;
  listeners.forEach(listener => listener(open));
}

export function useSidebarOpen(): boolean {
  const [open, setOpen] = useState(isOpen);
  useEffect(() => {
    listeners.add(setOpen);
    return () => { listeners.delete(setOpen); setSidebarOpen(false); };   // every page has its own sidebar: it starts closed
  }, []);
  return open;
}
