import { useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';

import { AuthCard } from '@/components/layout/AuthCard';
import { resetPassword } from '@/lib/allauth';
import { FormMessage } from '@/components/common/FormMessage';
import { errText } from '@/lib/errors';

export default function ResetPage() {
  const { t } = useTranslation();
  const [params] = useSearchParams();
  const key = params.get('key') ?? params.get('token') ?? '';
  const [password, setPassword] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState(false);
  const [isPending, setIsPending] = useState(false);

  const onSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setIsPending(true);
    try {
      await resetPassword(key, password);
      setSuccess(true);
    } catch (err) {
      setError(errText(err, t('auth.reset.failed')));
    } finally {
      setIsPending(false);
    }
  };

  if (!key) {
    return (
      <AuthCard>
        <div className="alert alert-danger py-2 mb-0" role="alert">
          {t('auth.reset.invalid')}
        </div>
      </AuthCard>
    );
  }

  return (
    <AuthCard>
      <h1 className="pg-title mb-3">{t('auth.reset.title')}</h1>
      {success ? (
        <>
          <div className="alert alert-success py-2 mb-3" role="status">
            {t('auth.reset.success')}
          </div>
          <Link to="/login" className="btn btn-primary">
            {t('auth.login.submit')}
          </Link>
        </>
      ) : (
        <form onSubmit={onSubmit} className="d-flex flex-column gap-3">
          <FormMessage id="reset-error" msg={error ? { kind: 'err', text: error } : null} />
          <div>
            <label className="form-label small" htmlFor="reset-password">
              {t('auth.reset.newPassword')}
            </label>
            <input
              id="reset-password"
              type="password"
              autoComplete="new-password"
              autoFocus
              required
              className="form-control"
              aria-invalid={error ? true : undefined}
              aria-describedby={error ? 'reset-error' : undefined}
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
          </div>
          <button type="submit" className="btn btn-primary" disabled={isPending}>
            {isPending ? t('common.loading') : t('auth.reset.submit')}
          </button>
        </form>
      )}
    </AuthCard>
  );
}
