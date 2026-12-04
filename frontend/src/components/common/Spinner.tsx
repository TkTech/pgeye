import type { CSSProperties } from 'react';

type Size = 'sm' | 'lg';

interface Props {
  size?: Size;
  label?: string;
  ariaLabel?: string;
  className?: string;
}

const SIZES: Record<Size, { box: string; border: string }> = {
  sm: { box: '0.875rem', border: '0.15em' },
  lg: { box: '1.5rem', border: '0.2em' },
};

export function Spinner({ size = 'sm', label, ariaLabel, className }: Props) {
  const dims = SIZES[size];
  const style: CSSProperties = {
    width: dims.box,
    height: dims.box,
    borderWidth: dims.border,
  };
  const spinner = (
    <span
      className={`spinner-border text-secondary${className ? ` ${className}` : ''}`}
      role="status"
      aria-label={ariaLabel ?? label ?? 'Loading'}
      style={style}
    />
  );
  if (!label) return spinner;
  return (
    <div className="pg-empty d-flex flex-column align-items-center gap-2 py-4">
      {spinner}
      <div className="text-secondary small">{label}</div>
    </div>
  );
}
