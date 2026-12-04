import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';

import { getAuthConfig, providerRedirect } from '@/lib/allauth';

export function SocialLoginButtons({ callbackUrl }: { callbackUrl?: string | undefined }) {
  const { t } = useTranslation();
  const { data } = useQuery({
    queryKey: ['allauth', 'config'],
    queryFn: getAuthConfig,
    staleTime: Infinity,
  });

  const providers = (data?.socialaccount?.providers ?? []).filter(
    (p) => !p.id.startsWith('saml'),
  );
  if (providers.length === 0) return null;

  return (
    <div className="d-flex flex-column gap-2 mt-3 pt-3 border-top">
      {providers.map((p) => (
        <button
          key={p.id}
          type="button"
          className="btn btn-outline-secondary"
          onClick={() => providerRedirect(p.id, callbackUrl)}
        >
          {t('auth.social.continueWith', { name: p.name })}
        </button>
      ))}
    </div>
  );
}
