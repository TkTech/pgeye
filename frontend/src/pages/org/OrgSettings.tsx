import { Navigate } from 'react-router-dom';
import { useTranslation } from 'react-i18next';

import { PageHeader } from '@/components/common/PageHeader';
import { useAuth } from '@/contexts/AuthContext';
import { canManageOrg, canOpenOrgSection, type OrgSection } from './sections';
import { UpgradeCallout } from './UpgradeCallout';

export default function OrgSettingsPage({ section }: { section: OrgSection }) {
  const { t } = useTranslation();
  const { activeOrg, organizations } = useAuth();
  const org = organizations.find((item) => item.slug === activeOrg);
  if (!org) return <Navigate to="/targets" replace />;
  if (!canOpenOrgSection(section, org)) return <Navigate to="/org/general" replace />;

  const upgrade = section.upgrade?.(org.limits, t);
  const { Page } = section;
  return (
    <>
      <PageHeader title={section.label(t)} />
      {upgrade ? (
        <UpgradeCallout {...upgrade} showBillingLink={canManageOrg(org)} />
      ) : <Page key={org.id} />}
    </>
  );
}
