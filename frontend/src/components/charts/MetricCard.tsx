import type { ReactNode } from 'react';
import { Link } from 'react-router-dom';

import { Change } from '@/components/common/Change';
import { HelpTip } from '@/components/common/HelpTip';
import type { Versus } from '@/lib/versus';

import { Sparkline } from './Sparkline';

type Tone = 'warning' | 'danger' | 'success';

interface Props {
  label: ReactNode;
  value: ReactNode;
  hint?: ReactNode;
  help?: string;
  tone?: Tone | undefined;
  sparkline?: number[] | undefined;
  sparklineColorIndex?: number;
  change?: Versus | undefined;
  to?: string | undefined;
}

const TONE_CLASS: Record<Tone, string> = {
  warning: 'text-warning-emphasis',
  danger: 'text-danger-emphasis',
  success: 'text-success-emphasis',
};

export function MetricCard({
  label,
  value,
  hint,
  help,
  tone,
  sparkline,
  sparklineColorIndex = 0,
  change,
  to,
}: Props) {
  const valueClass = tone ? `pg-metric-value ${TONE_CLASS[tone]}` : 'pg-metric-value';
  const spark = sparkline && sparkline.length >= 2 ? sparkline : null;
  return (
    <div className={`card h-100${spark ? ' pg-metric-has-spark' : ''}`}>
      {spark ? (
        <div className="pg-metric-spark" aria-hidden="true">
          <Sparkline values={spark} fill colorIndex={sparklineColorIndex} />
        </div>
      ) : null}
      <div className="pg-metric-card">
        <div className="pg-metric-label d-flex align-items-center gap-1">
          {to ? <Link to={to} className="stretched-link pg-metric-link">{label}</Link> : <span>{label}</span>}
          {help ? (
            <span className="ms-auto d-inline-flex">
              <HelpTip text={help} />
            </span>
          ) : null}
        </div>
        <div className={valueClass}>
          {value}
          {change ? <Change {...change} /> : null}
        </div>
        {hint ? <div className="text-secondary small">{hint}</div> : null}
      </div>
    </div>
  );
}
