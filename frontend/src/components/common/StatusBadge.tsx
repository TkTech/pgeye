type Tone = 'success' | 'warning' | 'danger' | 'info' | 'secondary' | 'primary';

interface Props {
  tone?: Tone;
  children: React.ReactNode;
  dot?: boolean;
  className?: string;
}

export function StatusBadge({ tone = 'secondary', children, dot = false, className }: Props) {
  return (
    <span
      className={`badge d-inline-flex align-items-center gap-1 bg-${tone}-subtle text-${tone}-emphasis${dot ? ' pg-status-dot' : ''}${
        className ? ` ${className}` : ''
      }`}
    >
      {children}
    </span>
  );
}
