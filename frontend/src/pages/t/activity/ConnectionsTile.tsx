import { useTranslation } from 'react-i18next';

import { MetricCard } from '@/components/charts/MetricCard';
import { fmtPct } from '@/lib/format';
import type { ActivitySampleOut } from '@/lib/generated/models';

export function ConnectionsTile({ sample, max, trend, to }: {
  sample: ActivitySampleOut | null | undefined;
  max: number | null | undefined;
  trend?: number[];
  to?: string;
}) {
  const { t } = useTranslation();
  const used = sample
    ? sample.backends_active + sample.backends_idle + sample.backends_idle_in_transaction
    : null;
  const share = used !== null && max ? used / max : null;
  return (
    <MetricCard
      label={t('backends.tiles.connections')}
      help={t('backends.help.connections')}
      value={used ?? '-'}
      hint={share !== null && max
        ? t('backends.tiles.connectionsOf', { max, share: fmtPct(share) })
        : t('backends.tiles.connectionsNoLimit')}
      tone={share === null ? undefined : share >= 0.9 ? 'danger' : share >= 0.75 ? 'warning' : undefined}
      sparkline={trend}
      to={to}
    />
  );
}
