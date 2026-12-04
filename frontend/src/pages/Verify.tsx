import { useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';

import { AuthCard } from '@/components/layout/AuthCard';
import { verifyEmail, resendVerification } from '@/lib/allauth';
import { useAuth } from '@/contexts/AuthContext';
import { ApiError } from '@/lib/fetcher';

type Status = 'ready' | 'verifying' | 'success' | 'failed';

export default function VerifyPage() {
  const { t } = useTranslation();
  const [params] = useSearchParams();
  const key = params.get('key') ?? params.get('token') ?? '';
  const { loading, refetch, user } = useAuth();
  const [status, setStatus] = useState<Status>('ready');
  const [resent, setResent] = useState(false);
  const [resendPending, setResendPending] = useState(false);

  const onVerify = async () => {
    setStatus('verifying');
    try {
      await verifyEmail(key);
      setStatus('success');
      void refetch();
    } catch {
      setStatus('failed');
    }
  };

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
      {!key ? (
        <>
          <p>{t('auth.verify.checkInbox')}</p>
          <Link to="/login" className="btn btn-primary">{t('auth.signup.signIn')}</Link>
        </>
      ) : (status === 'ready' || status === 'verifying') && (
        <button type="button" className="btn btn-primary" onClick={onVerify}
          disabled={loading || status === 'verifying'}>
          {status === 'verifying' ? t('auth.verify.verifying') : t('auth.verify.confirm')}
        </button>
      )}
      {status === 'success' ? (
        <>
          <div className="alert alert-success py-2 mb-3">{t('auth.verify.success')}</div>
          <Link to={user ? '/' : '/login'} className="btn btn-primary">
            {user ? t('auth.verify.continue') : t('auth.signup.signIn')}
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
