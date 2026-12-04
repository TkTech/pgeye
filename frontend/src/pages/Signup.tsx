import { useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { Trans, useTranslation } from 'react-i18next';

import { AuthCard } from '@/components/layout/AuthCard';
import { signup } from '@/lib/allauth';
import { useAuth } from '@/contexts/AuthContext';
import { SocialLoginButtons } from '@/components/common/SocialLoginButtons';
import { FormMessage } from '@/components/common/FormMessage';
import { errText } from '@/lib/errors';

export default function SignupPage() {
  const { t } = useTranslation();
  const { marketingEnabled } = useAuth();
  const navigate = useNavigate();
  const [form, setForm] = useState({
    email: '',
    password: '',
    full_name: '',
    organization_name: '',
  });
  const [error, setError] = useState<string | null>(null);
  const [isPending, setIsPending] = useState(false);

  const setField = (k: keyof typeof form) => (e: React.ChangeEvent<HTMLInputElement>) =>
    setForm((f) => ({ ...f, [k]: e.target.value }));

  const onSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setIsPending(true);
    try {
      await signup({
        email: form.email,
        password: form.password,
        full_name: form.full_name,
        organization_name: form.organization_name || 'My Organization',
      });
      navigate('/verify-email', { replace: true });
    } catch (err) {
      setError(errText(err, t('auth.signup.failed')));
    } finally {
      setIsPending(false);
    }
  };

  return (
    <AuthCard>
      <h1 className="pg-title mb-3">{t('auth.signup.title')}</h1>
      <form onSubmit={onSubmit} className="d-flex flex-column gap-3">
        <FormMessage id="signup-error" msg={error ? { kind: 'err', text: error } : null} />
        <div>
          <label className="form-label small" htmlFor="signup-email">
            {t('auth.signup.email')}
          </label>
          <input
            id="signup-email"
            type="email"
            autoComplete="email"
            required
            className="form-control"
            aria-invalid={error ? true : undefined}
            aria-describedby={error ? 'signup-error' : undefined}
            value={form.email}
            onChange={setField('email')}
          />
        </div>
        <div>
          <label className="form-label small" htmlFor="signup-password">
            {t('auth.signup.password')}
          </label>
          <input
            id="signup-password"
            type="password"
            autoComplete="new-password"
            required
            className="form-control"
            aria-invalid={error ? true : undefined}
            aria-describedby={error ? 'signup-error' : undefined}
            value={form.password}
            onChange={setField('password')}
          />
        </div>
        <div>
          <label className="form-label small" htmlFor="signup-full-name">
            {t('auth.signup.fullName')}
          </label>
          <input
            id="signup-full-name"
            type="text"
            autoComplete="name"
            className="form-control"
            value={form.full_name}
            onChange={setField('full_name')}
          />
        </div>
        <div>
          <label className="form-label small" htmlFor="signup-org-name">
            {t('auth.signup.orgName')}
          </label>
          <input
            id="signup-org-name"
            type="text"
            className="form-control"
            value={form.organization_name}
            onChange={setField('organization_name')}
          />
        </div>
        <button type="submit" className="btn btn-primary" disabled={isPending}>
          {isPending ? t('common.loading') : t('auth.signup.submit')}
        </button>
        {marketingEnabled && (
          <p className="small text-secondary mb-0">
            <Trans i18nKey="auth.signup.agreeTerms">
              By creating an account you agree to the <a href="/terms/">Terms</a> and the{' '}
              <a href="/privacy/">Privacy Policy</a>.
            </Trans>
          </p>
        )}
      </form>
      <SocialLoginButtons />
      <div className="mt-3 small text-secondary">
        {t('auth.signup.haveAccount')}{' '}
        <Link to="/login">{t('auth.signup.signIn')}</Link>
      </div>
    </AuthCard>
  );
}
