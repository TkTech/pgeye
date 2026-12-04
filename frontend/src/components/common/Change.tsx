import { ArrowDownRight, ArrowRight, ArrowUpRight } from 'lucide-react';
import { useTranslation } from 'react-i18next';

import type { Versus } from '@/lib/versus';

const percent = new Intl.NumberFormat(undefined, {
  style: 'percent',
  maximumFractionDigits: 0,
  signDisplay: 'exceptZero',
});

export function Change({ now, was, wasLabel }: Versus) {
  const { t } = useTranslation();
  if (now == null || was == null || (now === 0 && was === 0)) return null;
  const ratio = was === 0 ? Infinity : now / was;
  const Icon = now > was ? ArrowUpRight : now < was ? ArrowDownRight : ArrowRight;
  let text: string;
  if (was === 0) text = t('compare.new');
  // i18next-instrument-ignore
  else if (ratio >= 10) text = `${Math.round(ratio)}x`;
  else text = percent.format(ratio - 1);
  return (
    <span className="pg-change" title={wasLabel ? t('compare.was', { value: wasLabel }) : undefined}>
      <Icon size={12} aria-hidden="true" />
      {text}
    </span>
  );
}
