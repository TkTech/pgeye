import type { ReactNode } from 'react';

import { HelpTip } from './HelpTip';

interface Props {
  title?: ReactNode;
  subtitle?: ReactNode;
  actions?: ReactNode;
  help?: string;
  bodyClassName?: string;
  className?: string | undefined;
  id?: string;
  children: ReactNode;
}

export function DetailCard({
  title,
  subtitle,
  actions,
  help,
  bodyClassName = 'p-3',
  className,
  id,
  children,
}: Props) {
  return (
    <div className={`card${className ? ` ${className}` : ''}`} id={id}>
      {(title || actions || help) && (
        <div className="card-header d-flex flex-wrap align-items-center justify-content-between gap-2">
          <div>
            <h2 className="h6 fw-semibold mb-0">{title}</h2>
            {subtitle ? <div className="text-secondary small mt-1">{subtitle}</div> : null}
          </div>
          {actions || help ? (
            <div className="d-flex align-items-center gap-2 flex-wrap">
              {actions}
              {help ? <HelpTip text={help} /> : null}
            </div>
          ) : null}
        </div>
      )}
      <div className={bodyClassName}>{children}</div>
    </div>
  );
}
