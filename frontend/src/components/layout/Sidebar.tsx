import type { ReactNode } from 'react';
import { ChevronDown, type LucideIcon } from 'lucide-react';

export function Sidebar({ open, children }: { open: boolean; children: ReactNode }) {
  return (
    <aside className="pg-sidebar">
      <nav id="pg-navigation" className={`pg-navigation flex-column ${open ? 'd-flex' : 'd-none d-md-flex'}`}>
        {children}
      </nav>
    </aside>
  );
}

export function SidebarGroup({ label, icon: Icon, active, children }: {
  label: string; icon: LucideIcon; active: boolean; children: ReactNode;
}) {
  return <details className="pg-sidebar-group" open={active}>
    <summary className="pg-sidebar-link">
      <Icon size={16} /> {label} <ChevronDown size={14} className="ms-auto" />
    </summary>
    {children}
  </details>;
}
