import { useEffect, useMemo, useRef } from 'react';
import type { ReactNode } from 'react';
import { useQueryClient } from '@tanstack/react-query';

import i18n, { isSupportedLocale } from '@/i18n';
import { getBootstrapQueryKey, useBootstrap } from '@/lib/generated/auth/auth';
import type { BootstrapOut } from '@/lib/generated/models';
import { setActiveOrg } from '@/lib/fetcher';

import { AuthContext, type AuthState } from './AuthContext';

export function AuthProvider({ children }: { children: ReactNode }) {
  const { data, isLoading, refetch } = useBootstrap<BootstrapOut>();
  const qc = useQueryClient();

  const activeOrg = data?.active_organization ?? null;

  const prevOrg = useRef<string | null>(null);
  useEffect(() => {
    setActiveOrg(activeOrg);
    const previous = prevOrg.current;
    prevOrg.current = activeOrg;
    if (previous !== null && previous !== activeOrg) {
      const [bootstrapKey] = getBootstrapQueryKey();
      qc.removeQueries({ predicate: (q) => q.queryKey[0] !== bootstrapKey });
    }
  }, [activeOrg, qc]);

  const savedLocale = data?.user?.locale;
  useEffect(() => {
    if (savedLocale && isSupportedLocale(savedLocale) && i18n.language !== savedLocale) {
      void i18n.changeLanguage(savedLocale);
    }
  }, [savedLocale]);

  const value = useMemo<AuthState>(
    () => ({
      loading: isLoading,
      marketingEnabled: data?.marketing_enabled ?? false,
      user: data?.user ?? null,
      organizations: data?.organizations ?? [],
      activeOrg,
      refetch: async () => {
        await refetch();
      },
    }),
    [data, isLoading, activeOrg, refetch],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}
