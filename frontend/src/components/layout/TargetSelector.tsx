import { Settings } from 'lucide-react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';

import { useListTargets } from '@/lib/generated/targets/targets';
import type { TargetOut } from '@/lib/generated/models';

export function TargetSelector() {
  const { t } = useTranslation();
  const { data: targets = [], isLoading } = useListTargets<TargetOut[]>();
  const { targetId } = useParams<{ targetId?: string }>();
  const navigate = useNavigate();
  const manageLabel = t('nav.manageTargets');

  return (
    <div className="input-group input-group-sm">
      <select
        className="form-select"
        aria-label={t('targets.selectorLabel')}
        value={targetId ?? ''}
        onChange={(e) => {
          const id = e.target.value;
          if (id) navigate(`/t/${id}/overview`);
        }}
        disabled={isLoading || targets.length === 0}
      >
        {targetId ? null : (
          <option value="" disabled>
            {targets.length === 0 ? t('targets.selectorEmpty') : t('targets.selectorPlaceholder')}
          </option>
        )}
        {targets.map((target) => (
          <option key={target.id} value={target.id}>
            {target.name}
          </option>
        ))}
      </select>
      <Link
        to="/targets"
        className="btn btn-outline-secondary border d-inline-flex align-items-center"
        aria-label={manageLabel}
        title={manageLabel}
      >
        <Settings size={16} aria-hidden="true" />
      </Link>
    </div>
  );
}
