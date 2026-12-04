import { useEffect, useState } from 'react';
import { Link, useHref, useNavigate, useParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';

import { AuthCard } from '@/components/layout/AuthCard';
import {
  useAcceptInvitation,
  usePreviewInvitation,
} from '@/lib/generated/invitations/invitations';
import LoginPage from './Login';
import { logout } from '@/lib/allauth';
import { useAuth } from '@/contexts/AuthContext';
import { FormMessage } from '@/components/common/FormMessage';
import { Spinner } from '@/components/common/Spinner';
import { errText } from '@/lib/errors';

export default function AcceptInvitationPage() {
  const { t } = useTranslation();
  const { token = '' } = useParams<{ token: string }>();
  const navigate = useNavigate();
  const invitationUrl = useHref(`/accept-invite/${encodeURIComponent(token)}`);
  const [switching, setSwitching] = useState(false);
  const { loading, user, refetch } = useAuth();
  const preview = usePreviewInvitation({ token });
  const accept = useAcceptInvitation();
  const [password, setPassword] = useState('');
  const [fullName, setFullName] = useState('');
  const [err, setErr] = useState<string | null>(null);
  const [done, setDone] = useState(false);

  useEffect(() => {
    if (done) {
      const t = setTimeout(() => navigate('/'), 800);
      return () => clearTimeout(t);
    }
  }, [done, navigate]);

  if (loading || preview.isLoading) {
    return (
      <div className="d-flex align-items-center justify-content-center vh-100">
        <Spinner size="lg" label={t('common.loading')} />
      </div>
    );
  }

  if (preview.isError || !preview.data) {
    return (
      <AuthCard>
        <div className="alert alert-danger py-2 mb-3" role="alert">
          {t('invitation.invalid')}
        </div>
        <Link to="/login" className="btn btn-outline-primary">
          {t('auth.forgot.backToLogin')}
        </Link>
      </AuthCard>
    );
  }

  const data = preview.data;
  const emailMismatch = !!user && user.email.toLowerCase() !== data.invited_email.toLowerCase();

  if (!user && !data.requires_signup && !done) {
    return <LoginPage initialEmail={data.invited_email} callbackUrl={invitationUrl}
      title={t('invitation.title', { org: data.organization_name })} />;
  }

  const switchAccount = async () => {
    setSwitching(true);
    setErr(null);
    try {
      await logout();
      window.location.replace(invitationUrl);
    } catch (error) {
      setErr(errText(error, t('common.failed')));
      setSwitching(false);
    }
  };

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setErr(null);
    try {
      await accept.mutateAsync({
        data: {
          token,
          ...(!user && { password, full_name: fullName }),
        },
      });
      setDone(true);
      refetch();
    } catch (e) {
      setErr(errText(e, t('invitation.failed')));
    }
  };

  return (
    <AuthCard>
      <h1 className="pg-title mb-3">{t('invitation.title', { org: data.organization_name })}</h1>

      {done ? (
        <div className="alert alert-success py-2 mb-0" role="status">
          {t('invitation.accepted')}
        </div>
      ) : emailMismatch ? (
        <>
          <div className="alert alert-warning py-2 mb-3" role="alert">
            {t('invitation.mismatch')}
          </div>
          <div className="text-secondary small mb-2">
            {t('auth.profile.emailCurrent')}: <strong>{user!.email}</strong>
          </div>
          <div className="text-secondary small mb-3">
            {t('invitation.invitedEmail')}: <strong>{data.invited_email}</strong>
          </div>
          <FormMessage msg={err ? { kind: 'err', text: err } : null} />
          <button type="button" className="btn btn-outline-primary" onClick={switchAccount} disabled={switching}>
            {t('invitation.switchAccount')}
          </button>
        </>
      ) : (
        <form onSubmit={submit} className="d-flex flex-column gap-3">
          <FormMessage id="invitation-error" msg={err ? { kind: 'err', text: err } : null} />
          {!user ? (
            <>
              <div>
                <label className="form-label small" htmlFor="invitation-email">
                  {t('auth.login.email')}
                </label>
                <input
                  id="invitation-email"
                  type="email"
                  className="form-control"
                  value={data.invited_email}
                  disabled
                />
              </div>
              <div>
                <label className="form-label small" htmlFor="invitation-full-name">
                  {t('invitation.fullName')}
                </label>
                <input
                  id="invitation-full-name"
                  type="text"
                  autoComplete="name"
                  className="form-control"
                  value={fullName}
                  onChange={(e) => setFullName(e.target.value)}
                />
              </div>
              <div>
                <label className="form-label small" htmlFor="invitation-password">
                  {t('invitation.password')}
                </label>
                <input
                  id="invitation-password"
                  type="password"
                  autoComplete="new-password"
                  required
                  className="form-control"
                  aria-invalid={err ? true : undefined}
                  aria-describedby={err ? 'invitation-error' : undefined}
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                />
              </div>
            </>
          ) : (
            <div className="text-secondary small">
              {t('auth.profile.emailCurrent')}: <strong>{user.email}</strong>
            </div>
          )}
          <p className="text-secondary small mb-0">
            {t('invitation.subtitle', {
              inviter: data.inviter_email ?? 'An admin',
              org: data.organization_name,
              role: data.role,
            })}
          </p>
          <button type="submit" className="btn btn-primary" disabled={accept.isPending}>
            {accept.isPending ? t('common.loading') : t('invitation.accept')}
          </button>
        </form>
      )}
    </AuthCard>
  );
}
