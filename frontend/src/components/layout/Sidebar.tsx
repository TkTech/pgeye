import type { ReactNode } from 'react';

export function Sidebar({ open, children }: { open: boolean; children: ReactNode }) {
  return (
    <aside className="pg-sidebar">
      <nav id="pg-navigation" className={`pg-navigation flex-column ${open ? 'd-flex' : 'd-none d-md-flex'}`}>
        {children}
      </nav>
    </aside>
  );
}
