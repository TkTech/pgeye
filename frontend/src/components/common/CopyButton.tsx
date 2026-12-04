import { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Check, Copy } from 'lucide-react';

interface Props {
  text: string;
  label?: string;
  className?: string;
}

export function CopyButton({ text, label, className }: Props) {
  const { t } = useTranslation();
  const [copied, setCopied] = useState(false);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);

  useEffect(() => () => clearTimeout(timer.current), []);

  const copy = async () => {
    await navigator.clipboard.writeText(text);
    setCopied(true);
    clearTimeout(timer.current);
    timer.current = setTimeout(() => setCopied(false), 1500);
  };

  return (
    <button
      type="button"
      className={className ?? 'btn btn-sm btn-outline-secondary'}
      onClick={copy}
      aria-label={label ? undefined : t('common.copy')}
    >
      {copied ? <Check size={14} /> : <Copy size={14} />}
      {label ? <span className="ms-1">{copied ? t('common.copied') : label}</span> : null}
    </button>
  );
}
