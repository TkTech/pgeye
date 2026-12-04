import { AlertTriangle, CheckCircle2 } from 'lucide-react';

export type MessageKind = 'ok' | 'err';
export interface Message {
  kind: MessageKind;
  text: string;
}

interface Props {
  msg: Message | null;
  id?: string;
  className?: string;
}

export function FormMessage({ msg, id, className }: Props) {
  if (!msg) return null;
  const ok = msg.kind === 'ok';
  const Icon = ok ? CheckCircle2 : AlertTriangle;
  return (
    <div
      id={id}
      role={ok ? 'status' : 'alert'}
      className={`alert d-flex align-items-center gap-2 py-2 mb-0 alert-${
        ok ? 'success' : 'danger'
      }${className ? ` ${className}` : ''}`}
    >
      <Icon size={16} className="flex-shrink-0" aria-hidden="true" />
      <span>{msg.text}</span>
    </div>
  );
}
