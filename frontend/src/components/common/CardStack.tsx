import type { ReactNode } from 'react';

export function CardStack({
  gap = 3,
  children,
}: {
  gap?: 3 | 4;
  children: ReactNode;
}) {
  return <div className={`d-flex flex-column gap-${gap}`}>{children}</div>;
}
