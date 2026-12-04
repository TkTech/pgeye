import { useTranslation } from 'react-i18next';

import { StatusBadge } from '@/components/common/StatusBadge';
import { oneOf } from '@/lib/i18nKeys';
import { AlertTriangle, CheckCircle2, Info, Lightbulb } from 'lucide-react';

import { LEVELS } from './vocab';

const STYLES = {
  alarm: { tone: 'danger', Icon: AlertTriangle },
  suggestion: { tone: 'warning', Icon: Lightbulb },
  info: { tone: 'info', Icon: Info },
} as const satisfies Record<string, { tone: string; Icon: typeof Info }>;

export function LevelBadge({ level, resolved }: { level: string; resolved?: boolean }) {
  const { t } = useTranslation();
  if (resolved) {
    return (
      <StatusBadge tone="success">
        <CheckCircle2 size={12} />
        {t('advisor.status.resolved')}
      </StatusBadge>
    );
  }
  const known = oneOf(level, LEVELS, 'info');
  const { tone, Icon } = STYLES[known];
  return (
    <StatusBadge tone={tone}>
      <Icon size={12} />
      {t(`advisor.level.${known}`)}
    </StatusBadge>
  );
}
