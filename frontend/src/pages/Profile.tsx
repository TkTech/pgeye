import { useEffect, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { useTranslation } from 'react-i18next';

import { useDeleteAccount, useUpdateProfile } from '@/lib/generated/auth/auth';
import { changePassword, requestEmailChange } from '@/lib/allauth';
import { useAuth } from '@/contexts/AuthContext';
import { CardStack } from '@/components/common/CardStack';
import { PageHeader } from '@/components/common/PageHeader';
import { EmailPreferences } from '@/components/notifications/EmailPreferences';
import { TwoFactorSection } from '@/components/security/TwoFactorSection';
import { SecurityActivity } from '@/components/security/SecurityActivity';
import { SessionsSection } from '@/components/security/SessionsSection';
import { usePasswordConfirm } from '@/components/security/usePasswordConfirm';
import { PasswordConfirmPanel } from '@/components/security/PasswordConfirm';
import { FormMessage, type Message } from '@/components/common/FormMessage';
import { errText } from '@/lib/errors';
import { SUPPORTED_LOCALES } from '@/i18n';

export default function ProfilePage() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const { user, refetch } = useAuth();
  const { hash } = useLocation();

  useEffect(() => {
    if (!hash) return;
    const el = document.getElementById(hash.slice(1));
    if (!el) return;
    el.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }, [hash]);

  const [profileMsg, setProfileMsg] = useState<Message | null>(null);
  const [fullName, setFullName] = useState(user?.full_name ?? '');
  const [locale, setLocale] = useState(user?.locale ?? 'en');
  const profile = useUpdateProfile();

  const [pwMsg, setPwMsg] = useState<Message | null>(null);
  const [currentPw, setCurrentPw] = useState('');
  const [newPw, setNewPw] = useState('');
  const [pwPending, setPwPending] = useState(false);

  const [emailMsg, setEmailMsg] = useState<Message | null>(null);
  const [newEmail, setNewEmail] = useState('');
  const [emailPending, setEmailPending] = useState(false);
  const emailReauth = usePasswordConfirm((err) =>
    setEmailMsg({ kind: 'err', text: errText(err, t('common.failed')) }),
  );

  const [deleteMsg, setDeleteMsg] = useState<string | null>(null);
  const [deleteEmail, setDeleteEmail] = useState('');
  const del = useDeleteAccount();
  const deleteReauth = usePasswordConfirm((err) =>
    setDeleteMsg(errText(err, t('common.failed'))),
  );

  const profileErr = profileMsg?.kind === 'err';
  const pwErr = pwMsg?.kind === 'err';
  const emailErr = emailMsg?.kind === 'err';

  const submitProfile = async (e: React.FormEvent) => {
    e.preventDefault();
    setProfileMsg(null);
    try {
      await profile.mutateAsync({ data: { full_name: fullName, locale } });
      setProfileMsg({ kind: 'ok', text: t('auth.profile.saved') });
      refetch();
    } catch (err) {
      setProfileMsg({ kind: 'err', text: errText(err, t('common.failed')) });
    }
  };

  const submitPassword = async (e: React.FormEvent) => {
    e.preventDefault();
    setPwMsg(null);
    setPwPending(true);
    try {
      await changePassword(currentPw, newPw);
      setPwMsg({ kind: 'ok', text: t('auth.profile.passwordChanged') });
      setCurrentPw('');
      setNewPw('');
    } catch (err) {
      setPwMsg({ kind: 'err', text: errText(err, t('common.failed')) });
    } finally {
      setPwPending(false);
    }
  };

  const submitEmailChange = async (e: React.FormEvent) => {
    e.preventDefault();
    setEmailMsg(null);
    setEmailPending(true);
    try {
      await emailReauth.run(async () => {
        await requestEmailChange(newEmail);
        setEmailMsg({ kind: 'ok', text: t('auth.profile.emailRequested') });
        setNewEmail('');
      });
    } finally {
      setEmailPending(false);
    }
  };

  const submitDelete = async (e: React.FormEvent) => {
    e.preventDefault();
    setDeleteMsg(null);
    if (!window.confirm(t('auth.profile.deleteAccountWarn'))) return;
    await deleteReauth.run(async () => {
      await del.mutateAsync({ data: { confirm_email: deleteEmail } });
      navigate('/login');
    });
  };

  return (
    <>
      <PageHeader title={t('auth.profile.title')} />
      <div className="pg-panel">
        <CardStack gap={4}>
          <div className="card">
            <div className="card-body">
              <form onSubmit={submitProfile} className="d-flex flex-column gap-3">
                <FormMessage id="profile-msg" msg={profileMsg} />
                <div>
                  <label className="form-label small" htmlFor="profile-full-name">
                    {t('auth.profile.fullName')}
                  </label>
                  <input
                    id="profile-full-name"
                    type="text"
                    autoComplete="name"
                    className="form-control"
                    aria-invalid={profileErr || undefined}
                    aria-describedby={profileErr ? 'profile-msg' : undefined}
                    value={fullName}
                    onChange={(e) => setFullName(e.target.value)}
                  />
                </div>
                <div>
                  <label className="form-label small" htmlFor="profile-locale">
                    {t('auth.profile.locale')}
                  </label>
                  <select
                    id="profile-locale"
                    className="form-select"
                    aria-invalid={profileErr || undefined}
                    aria-describedby={profileErr ? 'profile-msg' : undefined}
                    value={locale}
                    onChange={(e) => setLocale(e.target.value)}
                  >
                    {SUPPORTED_LOCALES.map((l) => (
                      <option key={l.code} value={l.code}>
                        {l.label}
                      </option>
                    ))}
                  </select>
                </div>
                <button type="submit" className="btn btn-primary align-self-start" disabled={profile.isPending}>
                  {profile.isPending ? t('common.loading') : t('auth.profile.save')}
                </button>
              </form>
            </div>
          </div>

          <div className="card">
            <div className="card-body">
              <h2 className="h6 mb-3">{t('auth.profile.passwordSection')}</h2>
              <form onSubmit={submitPassword} className="d-flex flex-column gap-3">
                <FormMessage id="profile-password-msg" msg={pwMsg} />
                <div>
                  <label className="form-label small" htmlFor="profile-current-password">
                    {t('auth.profile.currentPassword')}
                  </label>
                  <input
                    id="profile-current-password"
                    type="password"
                    autoComplete="current-password"
                    required
                    className="form-control"
                    aria-invalid={pwErr || undefined}
                    aria-describedby={pwErr ? 'profile-password-msg' : undefined}
                    value={currentPw}
                    onChange={(e) => setCurrentPw(e.target.value)}
                  />
                </div>
                <div>
                  <label className="form-label small" htmlFor="profile-new-password">
                    {t('auth.profile.newPassword')}
                  </label>
                  <input
                    id="profile-new-password"
                    type="password"
                    autoComplete="new-password"
                    required
                    className="form-control"
                    aria-invalid={pwErr || undefined}
                    aria-describedby={pwErr ? 'profile-password-msg' : undefined}
                    value={newPw}
                    onChange={(e) => setNewPw(e.target.value)}
                  />
                </div>
                <button type="submit" className="btn btn-primary align-self-start" disabled={pwPending}>
                  {pwPending ? t('common.loading') : t('auth.profile.passwordSubmit')}
                </button>
              </form>
            </div>
          </div>

          <TwoFactorSection />

          <div className="card" id="notifications">
            <div className="card-body">
              <EmailPreferences />
            </div>
          </div>

          <SessionsSection />
          <SecurityActivity />

          <div className="card">
            <div className="card-body">
              <h2 className="h6 mb-3">{t('auth.profile.emailSection')}</h2>
              <div className="text-secondary small mb-2">
                {t('auth.profile.emailCurrent')}: <strong>{user?.email}</strong>
              </div>
              <p className="text-secondary small mb-3">{t('auth.profile.emailChangeHint')}</p>
              <form onSubmit={submitEmailChange} className="d-flex flex-column gap-3">
                <FormMessage id="profile-email-msg" msg={emailMsg} />
                <div>
                  <label className="form-label small" htmlFor="profile-new-email">
                    {t('auth.profile.emailNew')}
                  </label>
                  <input
                    id="profile-new-email"
                    type="email"
                    autoComplete="email"
                    required
                    className="form-control"
                    aria-invalid={emailErr || undefined}
                    aria-describedby={emailErr ? 'profile-email-msg' : undefined}
                    value={newEmail}
                    onChange={(e) => setNewEmail(e.target.value)}
                  />
                </div>
                <button type="submit" className="btn btn-primary align-self-start" disabled={emailPending}>
                  {emailPending ? t('common.loading') : t('auth.profile.emailSubmit')}
                </button>
              </form>
              {emailReauth.needsPassword ? (
                <div className="mt-3">
                  <PasswordConfirmPanel state={emailReauth} />
                </div>
              ) : null}
            </div>
          </div>

          <div className="card border-danger">
            <div className="card-body">
              <h2 className="h6 mb-2 text-danger">{t('auth.profile.dangerZone')}</h2>
              <h3 className="h6 mb-2">{t('auth.profile.deleteAccountTitle')}</h3>
              <p className="text-secondary small mb-3">{t('auth.profile.deleteAccountWarn')}</p>
              <form onSubmit={submitDelete} className="d-flex flex-column gap-3">
                <FormMessage
                  id="profile-delete-msg"
                  msg={deleteMsg ? { kind: 'err', text: deleteMsg } : null}
                />
                <div>
                  <label className="form-label small" htmlFor="profile-delete-email">
                    {t('auth.profile.deleteAccountEmailConfirm', { email: user?.email ?? '' })}
                  </label>
                  <input
                    id="profile-delete-email"
                    type="email"
                    autoComplete="off"
                    required
                    className="form-control"
                    aria-invalid={deleteMsg ? true : undefined}
                    aria-describedby={deleteMsg ? 'profile-delete-msg' : undefined}
                    value={deleteEmail}
                    onChange={(e) => setDeleteEmail(e.target.value)}
                  />
                </div>
                <button type="submit" className="btn btn-outline-danger align-self-start" disabled={del.isPending}>
                  {del.isPending ? t('common.loading') : t('auth.profile.deleteAccountSubmit')}
                </button>
              </form>
              {deleteReauth.needsPassword ? (
                <div className="mt-3">
                  <PasswordConfirmPanel state={deleteReauth} />
                </div>
              ) : null}
            </div>
          </div>
        </CardStack>
      </div>
    </>
  );
}
