import { createContext, useContext } from 'react';
import type { OrganizationOut, UserOut } from '@/lib/generated/models';

export interface AuthState {
  loading: boolean;
  marketingEnabled: boolean;
  user: UserOut | null;
  organizations: OrganizationOut[];
  activeOrg: string | null;
  refetch: () => Promise<void>;
}

export const AuthContext = createContext<AuthState | null>(null);

export function useAuth(): AuthState {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error('useAuth must be used inside AuthProvider');
  return ctx;
}
