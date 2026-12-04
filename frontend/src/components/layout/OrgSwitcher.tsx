import { useHref } from 'react-router-dom';
import { useTranslation } from 'react-i18next';

import { useSwitchOrganization } from '@/lib/generated/auth/auth';
import { useAuth } from '@/contexts/AuthContext';

export function OrgSwitcher() {
  const { t } = useTranslation();
  const home = useHref('/');
  const { organizations, activeOrg } = useAuth();
  const { mutate, isPending, isError } = useSwitchOrganization();

  if (organizations.length <= 1) {
    return null;
  }

  const onChange = (e: React.ChangeEvent<HTMLSelectElement>) => {
    const slug = e.target.value;
    if (!slug || slug === activeOrg) return;
    mutate({ data: { slug } }, { onSuccess: () => window.location.replace(home) });
  };

  return (
    <div className="px-3 pt-2 pb-1">
      <label className="form-label small text-secondary mb-1" htmlFor="pg-org-switcher">
        {t('org.switcher.label')}
      </label>
      <select
        id="pg-org-switcher"
        className="form-select form-select-sm"
        value={activeOrg ?? ''}
        onChange={onChange}
        disabled={isPending}
      >
        {organizations.map((o) => (
          <option key={o.slug} value={o.slug}>
            {o.name}
          </option>
        ))}
      </select>
      {isError ? <div className="small text-danger mt-1">{t('common.actionFailed')}</div> : null}
    </div>
  );
}
