import { X } from 'lucide-react';

interface Props {
  label: string;
  onClick: () => void;
  title?: string | undefined;
  pressed?: boolean;
}

export function FilterChip({ label, onClick, title, pressed }: Props) {
  const isToggle = pressed !== undefined;
  return (
    <button
      type="button"
      className="pg-filter-chip"
      title={title}
      aria-pressed={isToggle ? pressed : undefined}
      onClick={onClick}
    >
      {label}
      {!isToggle || pressed ? <X size={10} aria-hidden="true" /> : null}
    </button>
  );
}
