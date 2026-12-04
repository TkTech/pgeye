import { useState } from 'react';
import { Link } from 'react-router-dom';
import { useTranslation } from 'react-i18next';

import { AuthCard } from '@/components/layout/AuthCard';
import { requestPasswordReset } from '@/lib/allauth';

export default function ForgotPage() {
  const { t } = useTranslation();
  const [email, setEmail] = useState('');
  const [sent, setSent] = useState(false);
  const [isPending, setIsPending] = useState(false);

  const onSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setIsPending(true);
    try {
      await requestPasswordReset(email);
    } catch {
      // Show the same confirmation for every email address.
    } finally {
      setIsPending(false);
      setSent(true);
    }
  };

  return (
    <AuthCard>
      <h1 className="pg-title mb-3">{t('auth.forgot.title')}</h1>
      {sent ? (
        <div className="alert alert-success py-2 mb-3" role="status">
          {t('auth.forgot.sent')}
        </div>
      ) : (
        <form onSubmit={onSubmit} className="d-flex flex-column gap-3">
          <div>
            <label className="form-label small" htmlFor="forgot-email">
              {t('auth.login.email')}
            </label>
            <input
              id="forgot-email"
              type="email"
              autoComplete="email"
              autoFocus
              required
              className="form-control"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
            />
          </div>
          <button type="submit" className="btn btn-primary" disabled={isPending}>
            {isPending ? t('common.loading') : t('auth.forgot.submit')}
          </button>
        </form>
      )}
      <div className="mt-3 small text-secondary">
        <Link to="/login">{t('auth.forgot.backToLogin')}</Link>
      </div>
    </AuthCard>
  );
}
