import { useEffect, useEffectEvent, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';

import { AuthCard } from '@/components/layout/AuthCard';
import { verifyEmail, resendVerification } from '@/lib/allauth';
import { useAuth } from '@/contexts/AuthContext';
import { Spinner } from '@/components/common/Spinner';
import { ApiError } from '@/lib/fetcher';

type Status = 'verifying' | 'success' | 'failed';

export default function VerifyPage() {
  const { t } = useTranslation();
  const [params] = useSearchParams();
  const key = params.get('key') ?? params.get('token') ?? '';
  const { refetch, user } = useAuth();
  const [status, setStatus] = useState<Status>(key ? 'verifying' : 'failed');
  const [resent, setResent] = useState(false);
  const [resendPending, setResendPending] = useState(false);

  const refreshSession = useEffectEvent(refetch);
  useEffect(() => {
    if (!key) return;
    let mounted = true;
    (async () => {
      try {
        await verifyEmail(key);
        if (!mounted) return;
        setStatus('success');
        void refreshSession();
      } catch {
        if (mounted) setStatus('failed');
      }
    })();
    return () => {
      mounted = false;
    };
  }, [key]);

  const onResend = async () => {
    if (!user) return;
    setResendPending(true);
    try {
      await resendVerification(user.email);
      setResent(true);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) setStatus('failed');
    } finally {
      setResendPending(false);
    }
  };

  return (
    <AuthCard>
      <h1 className="pg-title mb-3">{t('auth.verify.title')}</h1>
      {status === 'verifying' ? (
        <div className="d-flex align-items-center gap-2">
          <Spinner ariaLabel={t('common.loading')} />
          <span>{t('auth.verify.verifying')}</span>
        </div>
      ) : null}
      {status === 'success' ? (
        <>
          <div className="alert alert-success py-2 mb-3">{t('auth.verify.success')}</div>
          <Link to="/" className="btn btn-primary">
            {t('auth.verify.continue')}
          </Link>
        </>
      ) : null}
      {status === 'failed' ? (
        <>
          <div className="alert alert-danger py-2 mb-3">{t('auth.verify.failed')}</div>
          {user ? (
            <button
              type="button"
              className="btn btn-outline-primary"
              onClick={onResend}
              disabled={resendPending || resent}
            >
              {resent ? t('auth.verify.resent') : t('auth.verify.resend')}
            </button>
          ) : (
            <Link to="/login" className="btn btn-outline-primary">
              {t('auth.forgot.backToLogin')}
            </Link>
          )}
        </>
      ) : null}
    </AuthCard>
  );
}
