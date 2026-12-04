import type { ReactNode } from 'react';

interface Props {
  title: ReactNode;
  actions?: ReactNode;
}

export function PageHeader({ title, actions }: Props) {
  return (
    <header className="d-flex flex-wrap align-items-center justify-content-between gap-3 mb-4">
      <h1 className="pg-title mb-0">{title}</h1>
      {actions ? <div className="d-flex flex-wrap gap-2">{actions}</div> : null}
    </header>
  );
}
