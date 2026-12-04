import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { useTranslation } from 'react-i18next';

import { AuthCard } from '@/components/layout/AuthCard';
import {
  login, logout, mfaAuthenticate, pendingLoginFlows, providerRedirect,
} from '@/lib/allauth';
import { ssoLookup } from '@/lib/generated/auth/auth';
import { useAuth } from '@/contexts/AuthContext';
import { SocialLoginButtons } from '@/components/common/SocialLoginButtons';
import { FormMessage } from '@/components/common/FormMessage';
import { errText } from '@/lib/errors';
import { ApiError } from '@/lib/fetcher';

export function AdminLoginPage() {
  const params = new URLSearchParams(window.location.search);
  const query = new URLSearchParams({ next: params.get('next') ?? '/admin/' });
  const callback = `/admin/login/?${query}`;
  return (
    <LoginPage
      callbackUrl={callback}
      onAuthenticated={() => window.location.replace(callback)}
      reauthenticateMfa={params.get('step') === 'reauthenticate'}
    />
  );
}

export default function LoginPage({ initialEmail = '', callbackUrl, title, reauthenticateMfa = false, onAuthenticated }: {
  initialEmail?: string;
  callbackUrl?: string;
  title?: string;
  reauthenticateMfa?: boolean;
  onAuthenticated?: () => void;
}) {
  const { t } = useTranslation();
  const { refetch } = useAuth();
  const [email, setEmail] = useState(initialEmail);
  const [password, setPassword] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [isPending, setIsPending] = useState(false);
  const [mfaStep, setMfaStep] = useState(reauthenticateMfa);
  const [verifyPending, setVerifyPending] = useState(false);
  const [mfaCode, setMfaCode] = useState('');
  const [step, setStep] = useState<'email' | 'password' | 'sso'>('email');
  const [ssoOrgSlug, setSsoOrgSlug] = useState<string | null>(null);
  const [ssoRequired, setSsoRequired] = useState(false);
  const passwordRef = useRef<HTMLInputElement>(null);
  const [samlSlug] = useState(() => new URLSearchParams(window.location.search).get('saml'));
  const [urlErrorCode] = useState(() => new URLSearchParams(window.location.search).get('error'));
  const [useOtherMethod, setUseOtherMethod] = useState(false);

  useEffect(() => {
    if (reauthenticateMfa) return;
    pendingLoginFlows()
      .then((flows) => {
        if (flows.includes('verify_email')) setVerifyPending(true);
        if (flows.includes('mfa_authenticate')) setMfaStep(true);
      })
      .catch(() => undefined);
  }, [reauthenticateMfa]);

  useEffect(() => {
    const url = new URL(window.location.href);
    if (url.searchParams.has('error')) {
      url.searchParams.delete('error');
      window.history.replaceState(null, '', url.toString());
    }
  }, []);

  const urlErrorText =
    urlErrorCode === 'sso_domain'
      ? t('auth.sso.errorDomain')
      : urlErrorCode === 'sso_required'
        ? t('auth.sso.errorRequired')
        : urlErrorCode === 'sso_paused'
          ? t('auth.sso.errorPaused')
          : urlErrorCode === 'sso_owner'
            ? t('auth.sso.errorOwner')
            : urlErrorCode === 'sso_seats'
              ? t('auth.sso.errorSeats')
              : urlErrorCode === 'social'
                ? t('auth.login.errorSocial')
                : null;

  useEffect(() => {
    if (step === 'password') passwordRef.current?.focus();
  }, [step]);

  const doLogin = async () => {
    const result = await login(email, password);
    if (result.pendingFlows.includes('verify_email')) {
      setVerifyPending(true);
      setPassword('');
      return;
    }
    if (!result.authenticated && result.pendingFlows.includes('mfa_authenticate')) {
      setMfaStep(true);
      return;
    }
    if (result.authenticated && onAuthenticated) onAuthenticated();
    else await refetch();
  };

  const onSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setIsPending(true);
    try {
      if (step === 'email') {
        if (password) {
          await doLogin();
          return;
        }
        const found = await ssoLookup({ email: email.trim() }).catch(() => ({
          sso: false as const,
          slug: null,
          required: false as const,
        }));
        if (found.sso && found.slug) {
          setSsoOrgSlug(found.slug);
          setSsoRequired(Boolean(found.required));
          setStep('sso');
        } else {
          setStep('password');
        }
        return;
      }
      await doLogin();
    } catch (err) {
      setError(errText(err, t('auth.login.failed')));
    } finally {
      setIsPending(false);
    }
  };

  const onSubmitMfa = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setIsPending(true);
    try {
      await mfaAuthenticate(mfaCode.trim(), reauthenticateMfa ? 'reauthenticate' : 'authenticate');
      if (onAuthenticated) onAuthenticated();
      else await refetch();
    } catch (err) {
      if (onAuthenticated && callbackUrl && err instanceof ApiError && [401, 409].includes(err.status)) {
        window.location.replace(callbackUrl);
        return;
      }
      setError(errText(err, t('auth.login.failed')));
    } finally {
      setIsPending(false);
    }
  };

  if (mfaStep) {
    return (
      <AuthCard>
        <h1 className="pg-title mb-3">{t('auth.mfa.title')}</h1>
        <form onSubmit={onSubmitMfa} className="d-flex flex-column gap-3">
          <FormMessage id="mfa-error" msg={error ? { kind: 'err', text: error } : null} />
          <input
            id="mfa-code"
            type="text"
            inputMode="numeric"
            autoComplete="one-time-code"
            autoFocus
            required
            className="form-control"
            placeholder={t('auth.mfa.codePlaceholder')}
            aria-label={t('auth.mfa.codePlaceholder')}
            aria-invalid={error ? true : undefined}
            aria-describedby={error ? 'mfa-error' : undefined}
            value={mfaCode}
            onChange={(e) => setMfaCode(e.target.value)}
          />
          <button type="submit" className="btn btn-primary" disabled={isPending}>
            {isPending ? t('common.loading') : t('auth.mfa.submit')}
          </button>
        </form>
        <p className="text-secondary small mt-3 mb-0">{t('auth.mfa.recoveryHint')}</p>
        {onAuthenticated && callbackUrl && (
          <button type="button" className="btn btn-link btn-sm px-0" onClick={async () => {
            try {
              await logout();
              window.location.replace(callbackUrl);
            } catch (err) {
              setError(errText(err, t('auth.login.failed')));
            }
          }}>{t('auth.forgot.backToLogin')}</button>
        )}
      </AuthCard>
    );
  }

  if (samlSlug && !useOtherMethod) {
    return (
      <AuthCard>
        {urlErrorText ? (
          <div className="alert alert-danger py-2" role="alert">
            {urlErrorText}
          </div>
        ) : null}
        <h1 className="pg-title mb-3">{t('auth.sso.cardTitle', { org: samlSlug })}</h1>
        <button
          type="button"
          className="btn btn-primary w-100"
          onClick={() => providerRedirect(`saml_${samlSlug}`, callbackUrl)}
        >
          {t('auth.sso.continueLong')}
        </button>
        <div className="mt-3 small">
          <button
            type="button"
            className="btn btn-link btn-sm p-0 text-secondary"
            onClick={() => setUseOtherMethod(true)}
          >
            {t('auth.sso.useDifferent')}
          </button>
        </div>
      </AuthCard>
    );
  }

  return (
    <AuthCard>
      {urlErrorText ? (
        <div className="alert alert-danger py-2" role="alert">
          {urlErrorText}
        </div>
      ) : null}
      <h1 className="pg-title mb-3">{title ?? t('auth.login.title')}</h1>
      {verifyPending && <p role="status">{t('auth.verify.checkInbox')}</p>}
      <form onSubmit={onSubmit} className="d-flex flex-column gap-3">
        <FormMessage id="login-error" msg={error ? { kind: 'err', text: error } : null} />
        <div>
          <label className="form-label small" htmlFor="login-email">
            {t('auth.login.email')}
          </label>
          <input
            id="login-email"
            type="email"
            name="email"
            autoComplete="username"
            autoFocus
            required
            readOnly={step !== 'email'}
            className={`form-control${step !== 'email' ? ' form-control-plaintext ps-2' : ''}`}
            aria-invalid={error ? true : undefined}
            aria-describedby={error ? 'login-error' : undefined}
            value={email}
            onChange={(e) => setEmail(e.target.value)}
          />
          {step !== 'email' ? (
            <button
              type="button"
              className="btn btn-link btn-sm p-0 text-secondary"
              onClick={() => {
                setStep('email');
                setSsoOrgSlug(null);
                setSsoRequired(false);
                setError(null);
              }}
            >
              {t('auth.login.changeEmail')}
            </button>
          ) : null}
        </div>
        {step === 'sso' && ssoOrgSlug ? (
          <>
            <p className="text-secondary small mb-0">
              {ssoRequired
                ? t('auth.sso.cardTextRequired', { slug: ssoOrgSlug })
                : t('auth.sso.cardText', { slug: ssoOrgSlug })}
            </p>
            <button
              type="button"
              className="btn btn-primary"
              onClick={() => providerRedirect(`saml_${ssoOrgSlug}`, callbackUrl)}
            >
              {t('auth.sso.continueLong')}
            </button>
            <button
              type="button"
              className="btn btn-link btn-sm p-0 text-secondary align-self-start"
              onClick={() => setStep('password')}
            >
              {ssoRequired ? t('auth.sso.ownerPassword') : t('auth.sso.usePassword')}
            </button>
          </>
        ) : null}
        <div className={step === 'password' ? '' : 'd-none'}>
          <label className="form-label small" htmlFor="login-password">
            {t('auth.login.password')}
          </label>
          <input
            id="login-password"
            ref={passwordRef}
            type="password"
            name="password"
            autoComplete="current-password"
            required={step === 'password'}
            className="form-control"
            aria-invalid={error ? true : undefined}
            aria-describedby={error ? 'login-error' : undefined}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
        </div>
        {step !== 'sso' ? (
          <button type="submit" className="btn btn-primary" disabled={isPending}>
            {isPending
              ? t('common.loading')
              : step === 'email'
                ? t('auth.login.continue')
                : t('auth.login.submit')}
          </button>
        ) : null}
      </form>
      {ssoRequired ? null : <SocialLoginButtons callbackUrl={callbackUrl} />}
      <div className="mt-3 small text-secondary d-flex justify-content-between">
        <span>
          {t('auth.login.noAccount')}{' '}
          <Link to="/signup">{t('auth.login.createOne')}</Link>
        </span>
        <Link to="/forgot">{t('auth.login.forgotPassword')}</Link>
      </div>
    </AuthCard>
  );
}
