import { useTranslation } from 'react-i18next';
import { Link } from 'react-router-dom';
import { Lock } from 'lucide-react';

import { DetailCard } from '@/components/common/DetailCard';

export function UpgradeCallout({
  title,
  description,
  showBillingLink,
}: {
  title: string;
  description: string;
  showBillingLink: boolean;
}) {
  const { t } = useTranslation();
  return (
    <DetailCard>
      <div className="d-flex flex-column align-items-center text-center gap-2 py-4">
        <Lock size={28} className="text-secondary" aria-hidden="true" />
        <h3 className="h5 mb-0">{title}</h3>
        <p className="text-secondary mb-2 pg-message-panel">
          {description}
        </p>
        {showBillingLink && (
          <Link to="/org/billing" className="btn btn-primary">{t('org.upgrade.cta')}</Link>
        )}
      </div>
    </DetailCard>
  );
}
