import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { QRCodeSVG } from 'qrcode.react';

import {
  activateTotp,
  deactivateTotp,
  getRecoveryCodes,
  getTotpStatus,
  listAuthenticators,
  regenerateRecoveryCodes,
} from '@/lib/allauth';
import type { RecoveryCodes, TotpStatus } from '@/lib/allauth';
import { errText } from '@/lib/errors';
import { usePasswordConfirm } from '@/components/security/usePasswordConfirm';
import { PasswordConfirmPanel } from '@/components/security/PasswordConfirm';
import { CopyButton } from '@/components/common/CopyButton';
import { FormMessage, type Message } from '@/components/common/FormMessage';
import { Spinner } from '@/components/common/Spinner';
import { StatusBadge } from '@/components/common/StatusBadge';

function formatTime(epochSeconds: number): string {
  return new Date(epochSeconds * 1000).toLocaleString();
}

export function TwoFactorSection() {
  const { t } = useTranslation();
  const forAdmin = new URLSearchParams(window.location.search).get('admin') === '2fa';
  const [msg, setMsg] = useState<Message | null>(null);
  const reauth = usePasswordConfirm((err) =>
    setMsg({ kind: 'err', text: errText(err, t('common.failed')) }),
  );

  const authenticators = useQuery({ queryKey: ['authenticators'], queryFn: listAuthenticators });
  const totp = authenticators.data?.find((a) => a.type === 'totp');

  const recoveryCounts = useQuery({
    queryKey: ['recovery-codes'],
    queryFn: getRecoveryCodes,
    enabled: Boolean(totp),
    retry: false,
  });

  const [enroll, setEnroll] = useState<TotpStatus | null>(null);
  const [code, setCode] = useState('');
  const [codesView, setCodesView] = useState<{ codes: RecoveryCodes; fresh: boolean } | null>(
    null,
  );

  const startEnroll = () => {
    setMsg(null);
    reauth.run(async () => {
      const status = await getTotpStatus();
      if (status.active) {
        authenticators.refetch();
        return;
      }
      setEnroll(status);
    });
  };

  const activate = (e: React.FormEvent) => {
    e.preventDefault();
    setMsg(null);
    reauth.run(async () => {
      await activateTotp(code.trim());
      const codes = await getRecoveryCodes();
      setEnroll(null);
      setCode('');
      if (codes) setCodesView({ codes, fresh: true });
      setMsg({ kind: 'ok', text: t('security.mfa.enabled') });
      authenticators.refetch();
      recoveryCounts.refetch();
    });
  };

  const viewCodes = () => {
    setMsg(null);
    reauth.run(async () => {
      const codes = await getRecoveryCodes();
      if (codes) setCodesView({ codes, fresh: false });
      recoveryCounts.refetch();
    });
  };

  const regenerate = () => {
    if (!window.confirm(t('security.recovery.regenerateConfirm'))) return;
    setMsg(null);
    reauth.run(async () => {
      const codes = await regenerateRecoveryCodes();
      if (codes) setCodesView({ codes, fresh: true });
      setMsg({ kind: 'ok', text: t('security.recovery.regenerated') });
      recoveryCounts.refetch();
    });
  };

  const disable = () => {
    if (!window.confirm(t('security.mfa.disableConfirm'))) return;
    setMsg(null);
    reauth.run(async () => {
      await deactivateTotp();
      setEnroll(null);
      setCodesView(null);
      setMsg({ kind: 'ok', text: t('security.mfa.disabled') });
      authenticators.refetch();
    });
  };

  if (authenticators.isLoading) {
    return (
      <div className="card">
        <div className="card-body">
          <h2 className="h6 mb-3">{t('security.mfa.title')}</h2>
          <Spinner ariaLabel={t('common.loading')} />
        </div>
      </div>
    );
  }

  return (
    <div className="card">
      <div className="card-body d-flex flex-column gap-3">
        <h2 className="h6 mb-0">{t('security.mfa.title')}</h2>

        <FormMessage
          msg={
            authenticators.isError
              ? { kind: 'err', text: errText(authenticators.error, t('common.failed')) }
              : null
          }
        />
        <FormMessage msg={msg} />
        {forAdmin && !totp ? (
          <div className="alert alert-info py-2 mb-0">{t('security.mfa.adminRequired')}</div>
        ) : null}
        {forAdmin && totp ? (
          <a className="btn btn-primary align-self-start" href="/admin/">
            {t('security.mfa.adminContinue')}
          </a>
        ) : null}
        {reauth.needsPassword ? <PasswordConfirmPanel state={reauth} /> : null}

        {codesView ? (
          <div className="border rounded p-3">
            {codesView.fresh ? (
              <div className="alert alert-warning py-2">{t('security.recovery.storeWarning')}</div>
            ) : null}
            <pre className="mb-2">{codesView.codes.unused_codes.join('\n')}</pre>
            <div className="d-flex gap-2">
              <CopyButton
                text={codesView.codes.unused_codes.join('\n')}
                label={t('security.recovery.copyAll')}
              />
              <button
                type="button"
                className="btn btn-sm btn-outline-secondary"
                onClick={() => setCodesView(null)}
              >
                {t('common.close')}
              </button>
            </div>
          </div>
        ) : null}

        {totp ? (
          <>
            <div className="small text-secondary">
              <StatusBadge tone="success" className="me-2">
                {t('security.mfa.statusActive')}
              </StatusBadge>
              {t('security.mfa.createdAt')}: {formatTime(totp.created_at)}
              {totp.last_used_at != null ? (
                <> · {t('security.mfa.lastUsedAt')}: {formatTime(totp.last_used_at)}</>
              ) : null}
            </div>
            <div className="small">
              {recoveryCounts.isLoading ? <Spinner ariaLabel={t('common.loading')} /> : null}
              {recoveryCounts.data
                ? t('security.recovery.counts', {
                    unused: recoveryCounts.data.unused_code_count,
                    total: recoveryCounts.data.total_code_count,
                  })
                : null}
              {recoveryCounts.isError ? (
                <span className="text-secondary">{t('security.recovery.countsLocked')}</span>
              ) : null}
            </div>
            <div className="d-flex gap-2 flex-wrap">
              <button type="button" className="btn btn-sm btn-outline-secondary" onClick={viewCodes}>
                {t('security.recovery.view')}
              </button>
              <button type="button" className="btn btn-sm btn-outline-secondary" onClick={regenerate}>
                {t('security.recovery.regenerate')}
              </button>
              <button type="button" className="btn btn-sm btn-outline-danger" onClick={disable}>
                {t('security.mfa.disable')}
              </button>
            </div>
          </>
        ) : enroll ? (
          <form onSubmit={activate} className="d-flex flex-column gap-3">
            <p className="text-secondary small mb-0">{t('security.mfa.scanHint')}</p>
            {enroll.totpUrl ? (
              <div className="bg-white rounded p-2 align-self-start">
                <QRCodeSVG value={enroll.totpUrl} size={168} />
              </div>
            ) : null}
            {enroll.secret ? (
              <div>
                <label className="form-label small">{t('security.mfa.secret')}</label>
                <div className="d-flex gap-2 align-items-center">
                  <code className="text-break">{enroll.secret}</code>
                  <CopyButton text={enroll.secret ?? ''} />
                </div>
              </div>
            ) : null}
            <div>
              <label className="form-label small" htmlFor="totp-code">
                {t('security.mfa.codeLabel')}
              </label>
              <input
                id="totp-code"
                type="text"
                inputMode="numeric"
                autoComplete="one-time-code"
                pattern="[0-9]*"
                maxLength={6}
                required
                className="form-control"
                style={{ maxWidth: 160 }}
                value={code}
                onChange={(e) => setCode(e.target.value)}
              />
            </div>
            <div className="d-flex gap-2">
              <button type="submit" className="btn btn-primary">
                {t('security.mfa.activate')}
              </button>
              <button
                type="button"
                className="btn btn-outline-secondary"
                onClick={() => {
                  setEnroll(null);
                  setCode('');
                }}
              >
                {t('common.cancel')}
              </button>
            </div>
          </form>
        ) : (
          <div className="d-flex flex-column gap-2 align-items-start">
            <p className="text-secondary small mb-0">{t('security.mfa.inactiveHint')}</p>
            <button type="button" className="btn btn-primary" onClick={startEnroll}>
              {t('security.mfa.enable')}
            </button>
          </div>
        )}
      </div>
    </div>
  );
}
