import { useId, useRef } from 'react';
import { PanelTabList, PanelTabPages, type PanelTab } from './PanelTabs';

export function TabbedPanel<Key extends string>({ label, tabs, active, onSelect }: {
  label: string; tabs: PanelTab<Key>[]; active: Key; onSelect: (tab: Key) => void;
}) {
  const id = useId();
  const header = useRef<HTMLDivElement>(null);
  function select(key: Key) {
    if (key === active) return;
    const bar = header.current;
    const panel = bar?.parentElement;
    // Switching from a pinned header should reveal the start of the new tab.
    if (bar && panel && bar.getBoundingClientRect().top > panel.getBoundingClientRect().top + panel.clientTop + 1)
      panel.scrollIntoView({ block: 'start' });
    onSelect(key);
  }
  return <div className="card pg-tabbed-panel">
    <div ref={header} className="card-header pg-tabbed-header">
      <PanelTabList id={id} tabs={tabs} active={active} label={label} onSelect={select} />
    </div>
    <PanelTabPages id={id} tabs={tabs} active={active} />
  </div>;
}
