import type { ReactNode, Ref } from 'react';

export interface PanelTab<Key extends string> {
  id: Key;
  label: string;
  content: ReactNode;
  disabled?: boolean;
  buttonRef?: Ref<HTMLButtonElement>;
}

interface TabsProps<Key extends string> {
  id: string; tabs: PanelTab<Key>[]; active: Key;
}

export function PanelTabList<Key extends string>({ id, tabs, active, label, onSelect, variant = 'panel' }:
  { id: string; active: Key; tabs: Omit<PanelTab<Key>, 'content'>[];
    variant?: 'panel' | 'inspector'; label: string; onSelect: (tab: Key) => void }) {
  return <div role="tablist" aria-label={label} className={variant === 'panel' ? 'pg-panel-tabs' : 'nav nav-tabs pg-plan-inspector-tabs'}>
    {tabs.map(tab => <button type="button" role="tab" id={id + '-tab-' + tab.id} key={tab.id} ref={tab.buttonRef}
      className={variant === 'panel' ? 'pg-panel-tab' : 'nav-link' + (tab.id === active ? ' active' : '')} title={tab.label} disabled={tab.disabled} aria-selected={tab.id === active}
      aria-controls={id + '-panel-' + tab.id} tabIndex={tab.id === active ? 0 : -1} onClick={() => onSelect(tab.id)}
      onKeyDown={e => {
        const enabled = tabs.filter(item => !item.disabled);
        const index = enabled.indexOf(tab);
        let next;
        switch (e.key) {
          case 'Home': next = enabled[0]; break;
          case 'End': next = enabled.at(-1); break;
          case 'ArrowLeft': next = enabled[(index + enabled.length - 1) % enabled.length]; break;
          case 'ArrowRight': next = enabled[(index + 1) % enabled.length]; break;
          default: return;
        }
        e.preventDefault();
        if (next) {
          onSelect(next.id);
          document.getElementById(id + '-tab-' + next.id)?.focus();
        }
      }}><span>{tab.label}</span></button>)}
  </div>;
}

export function PanelTabPages<Key extends string>({ id, tabs, active }: TabsProps<Key>) {
  return tabs.map(tab => <section key={tab.id} role="tabpanel" id={id + '-panel-' + tab.id}
      aria-labelledby={id + '-tab-' + tab.id} hidden={tab.id !== active} tabIndex={0}>{tab.content}</section>);
}
