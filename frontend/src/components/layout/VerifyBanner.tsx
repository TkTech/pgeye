import { useState } from 'react';
import { useTranslation } from 'react-i18next';

import { resendVerification } from '@/lib/allauth';
import { useAuth } from '@/contexts/AuthContext';

export function VerifyBanner() {
  const { t } = useTranslation();
  const { user } = useAuth();
  const [sent, setSent] = useState(false);
  const [isPending, setIsPending] = useState(false);

  const onResend = async () => {
    if (!user) return;
    setIsPending(true);
    try {
      await resendVerification(user.email);
      setSent(true);
    } catch {
      // Keep the resend action available after a failed request.
    } finally {
      setIsPending(false);
    }
  };

  return (
    <div
      className="alert alert-warning d-flex align-items-center justify-content-between py-2 px-3 mb-0 rounded-0"
      style={{ borderLeft: 0, borderRight: 0, borderTop: 0 }}
    >
      <span className="small">{t('auth.banner.unverified')}</span>
      <button
        type="button"
        className="btn btn-sm"
        style={{
          color: 'inherit',
          borderColor: 'currentColor',
          background: 'transparent',
        }}
        onClick={onResend}
        disabled={isPending || sent}
      >
        {sent ? t('auth.banner.sent') : isPending ? t('auth.banner.resending') : t('auth.banner.resend')}
      </button>
    </div>
  );
}
