import { useState } from 'react';
import { useTranslation } from 'react-i18next';

import {
  mfaAuthenticate, reauthenticate, REAUTH_NO_CREDENTIAL, REAUTH_REQUIRED,
} from '@/lib/allauth';
import { useAuth } from '@/contexts/AuthContext';
import { ApiError } from '@/lib/fetcher';
import { errText } from '@/lib/errors';

export interface PasswordConfirmState {
  needsPassword: boolean;
  kind: 'password' | 'code';
  error: string | null;
  busy: boolean;
  run: (action: () => Promise<void>) => Promise<void>;
  confirm: (secret: string) => Promise<void>;
  cancel: () => void;
}

function needsReauthentication(err: unknown): boolean {
  return err instanceof ApiError && err.detail === REAUTH_REQUIRED;
}

export function usePasswordConfirm(onError: (err: unknown) => void): PasswordConfirmState {
  const { t } = useTranslation();
  const { user } = useAuth();
  const kind = user?.has_usable_password === false ? 'code' : 'password';
  const [pending, setPending] = useState<(() => Promise<void>) | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const run = async (action: () => Promise<void>) => {
    try {
      await action();
    } catch (err) {
      if (needsReauthentication(err)) {
        setError(null);
        setPending(() => action);
      } else if (err instanceof ApiError && err.detail === REAUTH_NO_CREDENTIAL) {
        onError(new ApiError(err.status, t('security.reauthSignInAgain')));
      } else {
        onError(err);
      }
    }
  };

  const confirm = async (secret: string) => {
    if (!pending) return;
    setBusy(true);
    setError(null);
    try {
      if (kind === 'password') await reauthenticate(secret);
      else await mfaAuthenticate(secret.trim(), 'reauthenticate');
    } catch (err) {
      setError(errText(err, t('security.reauthFailed')));
      setBusy(false);
      return;
    }
    const action = pending;
    setPending(null);
    setBusy(false);
    await run(action);
  };

  const cancel = () => {
    setPending(null);
    setError(null);
  };

  return { needsPassword: pending !== null, kind, error, busy, run, confirm, cancel };
}
