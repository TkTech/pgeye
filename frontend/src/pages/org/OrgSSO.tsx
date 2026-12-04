import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Link } from 'react-router-dom';

import {
  useGetCurrentOrg,
  useGetSsoConfig,
  useUpdateSsoConfig,
  useListDomains,
  useAddDomain,
  useVerifyDomain,
  useRemoveDomain,
} from '@/lib/generated/orgs/orgs';
import type { SSOConfigIn } from '@/lib/generated/models';
import { CopyButton } from '@/components/common/CopyButton';
import { FormMessage, type Message } from '@/components/common/FormMessage';
import { Spinner } from '@/components/common/Spinner';
import { StatusBadge } from '@/components/common/StatusBadge';
import { errText } from '@/lib/errors';
import { PasswordConfirmPanel } from '@/components/security/PasswordConfirm';
import { disconnectProvider, providerRedirect, reauthenticate } from '@/lib/allauth';
import { useAuth } from '@/contexts/AuthContext';
import { usePasswordConfirm, type PasswordConfirmState } from '@/components/security/usePasswordConfirm';

export default function OrgSSOPage() {
  const { t } = useTranslation();
  const org = useGetCurrentOrg();
  const { user } = useAuth();
  const config = useGetSsoConfig();
  const update = useUpdateSsoConfig();
  const domains = useListDomains();
  const addDomain = useAddDomain();
  const verifyDomain = useVerifyDomain();
  const removeDomain = useRemoveDomain();

  const [linkError, setLinkError] = useState(() => new URLSearchParams(window.location.search).has('error'));
  useEffect(() => {
    if (linkError) {
      const url = new URL(window.location.href);
      url.searchParams.delete('error');
      window.history.replaceState(null, '', url);
    }
  }, [linkError]);

  const [draft, setDraft] = useState<SSOConfigIn | null>(null);
  const [msg, setMsg] = useState<Message | null>(null);
  const [domainMsg, setDomainMsg] = useState<Message | null>(null);
  const [newDomain, setNewDomain] = useState('');
  const [pendingAction, setPendingAction] = useState<'require' | 'relax' | 'link' | 'unlink' | null>(null);
  const pendingRequire = pendingAction === 'require' ? true : pendingAction === 'relax' ? false : null;
  const [requireMsg, setRequireMsg] = useState<Message | null>(null);
  const [requireError, setRequireError] = useState<string | null>(null);
  const [confirmingRequire, setConfirmingRequire] = useState(false);

  const domainFail = (err: unknown): Message => ({
    kind: 'err',
    text: errText(err, t('common.actionFailed')),
  });

  const saveReauth = usePasswordConfirm((err) =>
    setMsg({ kind: 'err', text: errText(err, t('common.saveFailed')) }),
  );
  const domainReauth = usePasswordConfirm((err) => setDomainMsg(domainFail(err)));

  if (config.isError || domains.isError || org.isError) {
    return (
      <p className="text-secondary small p-3 mb-0">
        {errText(config.error ?? domains.error ?? org.error, t('common.loadFailed'))}
      </p>
    );
  }
  if (!config.data || !domains.data || !org.data) {
    return <Spinner />;
  }

  const isOwner = org.data.role === 'owner';
  const requireSso = config.data.require_sso;

  const form: SSOConfigIn = draft ?? {
    enabled: config.data.enabled,
    idp_entity_id: config.data.idp_entity_id,
    idp_sso_url: config.data.idp_sso_url,
    idp_x509cert: config.data.idp_x509cert,
    auto_join: config.data.auto_join,
    default_role: config.data.default_role,
    require_sso: requireSso,
  };

  const set = (patch: Partial<SSOConfigIn>) => setDraft({ ...form, ...patch });

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setMsg(null);
    await saveReauth.run(async () => {
      await update.mutateAsync({ data: form });
      config.refetch();
      setDraft(null);
      setMsg({ kind: 'ok', text: t('org.sso.saved') });
    });
  };

  const onToggleRequire = (next: boolean) => {
    setRequireMsg(null);
    setRequireError(null);
    setPendingAction(next === requireSso ? null : next ? 'require' : 'relax');
  };

  const passwordConfirm: PasswordConfirmState = {
    needsPassword: pendingAction !== null,
    kind: 'password',
    error: requireError,
    busy: confirmingRequire,
    run: (action) => action(),
    confirm: async (password) => {
      if (!pendingAction || !config.data || confirmingRequire) return;
      setConfirmingRequire(true);
      setRequireError(null);
      try {
        const current = config.data;
        await reauthenticate(password);
        const provider = `saml_${org.data.slug}`;
        if (pendingAction === 'link') {
          providerRedirect(provider, window.location.pathname, 'connect');
          return;
        }
        if (pendingAction === 'unlink') {
          if (current.owner_saml_uid) await disconnectProvider(provider, current.owner_saml_uid);
          await config.refetch();
          setPendingAction(null);
          return;
        }
        const require = pendingAction === 'require';
        await update.mutateAsync({
          data: {
            enabled: current.enabled,
            idp_entity_id: current.idp_entity_id,
            idp_sso_url: current.idp_sso_url,
            idp_x509cert: current.idp_x509cert,
            auto_join: current.auto_join,
            default_role: current.default_role,
            require_sso: require,
          },
        });
        setDraft((d) => (d ? { ...d, require_sso: require } : d));
        await config.refetch();
        setPendingAction(null);
        setRequireMsg({ kind: 'ok', text: t('org.sso.requireSaved') });
      } catch (err) {
        setRequireError(errText(err, t('common.saveFailed')));
      } finally {
        setConfirmingRequire(false);
      }
    },
    cancel: () => {
      setPendingAction(null);
      setRequireError(null);
    },
  };

  const onAddDomain = async (e: React.FormEvent) => {
    e.preventDefault();
    const domain = newDomain.trim();
    if (!domain) return;
    setDomainMsg(null);
    try {
      await addDomain.mutateAsync({ data: { domain } });
      setNewDomain('');
      domains.refetch();
    } catch (err) {
      setDomainMsg(domainFail(err));
    }
  };

  const onVerifyDomain = async (domainId: string) => {
    setDomainMsg(null);
    await domainReauth.run(async () => {
      await verifyDomain.mutateAsync({ domainId });
      domains.refetch();
      config.refetch();
    });
  };

  const onRemoveDomain = async (domainId: string) => {
    if (!window.confirm(t('org.sso.domainRemoveConfirm'))) return;
    setDomainMsg(null);
    await domainReauth.run(async () => {
      await removeDomain.mutateAsync({ domainId });
      domains.refetch();
      config.refetch();
    });
  };

  const spDetails: { key: string; label: string; value: string }[] = [
    { key: 'metadata', label: t('org.sso.metadataUrl'), value: config.data.sp_metadata_url },
    { key: 'acs', label: t('org.sso.acsUrl'), value: config.data.sp_acs_url },
    { key: 'login', label: t('org.sso.loginUrl'), value: config.data.login_url },
  ];

  return (
    <div className="d-flex flex-column gap-4 pg-panel">
      {config.data.sso_paused ? (
        <div className="alert alert-warning mb-0">{t('org.sso.pausedWarning')}</div>
      ) : null}
      <div className="card">
        <div className="card-body">
          <h2 className="h6 mb-2">{t('org.sso.domainsTitle')}</h2>
          <p className="text-secondary small">{t('org.sso.domainsIntro')}</p>
          {requireSso ? (
            <p className="text-secondary small">{t('org.sso.domainsLockedHint')}</p>
          ) : null}
          <FormMessage msg={domainMsg} className="mb-3" />
          {domainReauth.needsPassword && <PasswordConfirmPanel state={domainReauth} />}
          {domains.data.length ? (
            <ul className="list-group list-group-flush mb-3">
              {domains.data.map((d) => {
                const checking =
                  verifyDomain.isPending && verifyDomain.variables?.domainId === d.id;
                const removing =
                  removeDomain.isPending && removeDomain.variables?.domainId === d.id;
                return (
                  <li key={d.id} className="list-group-item px-0">
                    <div className="d-flex align-items-center gap-2 flex-wrap">
                      <span className="fw-medium">{d.domain}</span>
                      <StatusBadge tone={d.verified ? 'success' : 'warning'}>
                        {d.verified ? t('org.sso.domainVerified') : t('org.sso.domainPending')}
                      </StatusBadge>
                      {d.check_failing_since ? (
                        <StatusBadge tone="danger">
                          {t('org.sso.domainCheckFailing', {
                            when: new Date(d.check_failing_since).toLocaleString(),
                          })}
                        </StatusBadge>
                      ) : null}
                      {d.last_checked_at ? (
                        <span className="text-secondary small">
                          {t('org.sso.domainLastChecked', {
                            when: new Date(d.last_checked_at).toLocaleString(),
                          })}
                        </span>
                      ) : null}
                      <div className="ms-auto d-flex gap-2">
                        <button
                          type="button"
                          className="btn btn-sm btn-outline-secondary"
                          disabled={checking || domainReauth.needsPassword}
                          onClick={() => onVerifyDomain(d.id)}
                        >
                          {checking ? (
                            <Spinner ariaLabel={t('common.loading')} />
                          ) : (
                            t('org.sso.domainCheckNow')
                          )}
                        </button>
                        <button
                          type="button"
                          className="btn btn-sm btn-outline-danger"
                          disabled={removing || domainReauth.needsPassword || (requireSso && d.verified)}
                          onClick={() => onRemoveDomain(d.id)}
                        >
                          {t('org.sso.domainRemove')}
                        </button>
                      </div>
                    </div>
                    {!d.verified ? (
                      <div className="mt-2 small">
                        <p className="text-secondary mb-1">
                          {t('org.sso.domainTxtInstructions', { host: d.txt_record_host })}
                        </p>
                        <div className="d-flex gap-2 align-items-center">
                          <code className="flex-grow-1 text-break">{d.txt_record_value}</code>
                          <CopyButton text={d.txt_record_value} />
                        </div>
                      </div>
                    ) : null}
                  </li>
                );
              })}
            </ul>
          ) : (
            <p className="text-secondary small">{t('org.sso.domainsEmpty')}</p>
          )}
          <form onSubmit={onAddDomain} className="d-flex gap-2">
            <input
              type="text"
              required
              className="form-control"
              placeholder={t('org.sso.domainPlaceholder')}
              aria-label={t('org.sso.domainAddLabel')}
              value={newDomain}
              onChange={(e) => setNewDomain(e.target.value)}
            />
            <button
              type="submit"
              className="btn btn-outline-primary"
              disabled={addDomain.isPending}
            >
              {addDomain.isPending ? (
                <Spinner ariaLabel={t('common.loading')} />
              ) : (
                t('org.sso.domainAdd')
              )}
            </button>
          </form>
        </div>
      </div>

      <div className="card">
        <div className="card-body">
          <p className="text-secondary small">{t('org.sso.intro')}</p>
          {saveReauth.needsPassword && <PasswordConfirmPanel state={saveReauth} />}
          <form onSubmit={submit} className={saveReauth.needsPassword ? 'd-none' : 'd-flex flex-column gap-3'}>
            <FormMessage msg={msg} />
            {!config.data.has_verified_domain ? (
              <div className="alert alert-info py-2 mb-0">
                {t('org.sso.needsVerifiedDomain')}
              </div>
            ) : null}
            <div className="form-check form-switch">
              <input
                type="checkbox"
                className="form-check-input"
                id="sso-enabled"
                checked={form.enabled}
                disabled={!config.data.has_verified_domain || requireSso}
                onChange={(e) => set({ enabled: e.target.checked })}
              />
              <label className="form-check-label" htmlFor="sso-enabled">
                {t('org.sso.enabled')}
              </label>
              {requireSso ? (
                <div className="text-secondary small">{t('org.sso.enabledLockedHint')}</div>
              ) : null}
            </div>
            <div>
              <label className="form-label small" htmlFor="sso-idp-entity-id">
                {t('org.sso.idpEntityId')}
              </label>
              <input
                id="sso-idp-entity-id"
                type="text"
                className="form-control"
                value={form.idp_entity_id}
                onChange={(e) => set({ idp_entity_id: e.target.value })}
              />
            </div>
            <div>
              <label className="form-label small" htmlFor="sso-idp-sso-url">
                {t('org.sso.idpSsoUrl')}
              </label>
              <input
                id="sso-idp-sso-url"
                type="text"
                className="form-control"
                value={form.idp_sso_url}
                onChange={(e) => set({ idp_sso_url: e.target.value })}
              />
            </div>
            <div>
              <label className="form-label small" htmlFor="sso-idp-cert">
                {t('org.sso.idpCert')}
              </label>
              <textarea
                id="sso-idp-cert"
                className="form-control font-monospace"
                rows={6}
                value={form.idp_x509cert}
                onChange={(e) => set({ idp_x509cert: e.target.value })}
              />
            </div>
            <div className="form-check">
              <input
                type="checkbox"
                className="form-check-input"
                id="sso-auto-join"
                checked={!!form.auto_join}
                onChange={(e) => set({ auto_join: e.target.checked })}
              />
              <label className="form-check-label" htmlFor="sso-auto-join">
                {t('org.sso.autoJoin')}
              </label>
            </div>
            {form.auto_join ? (
              <div>
                <label className="form-label small" htmlFor="sso-default-role">
                  {t('org.sso.defaultRole')}
                </label>
                <select
                  id="sso-default-role"
                  className="form-select"
                  value={form.default_role}
                  onChange={(e) => set({ default_role: e.target.value })}
                >
                  <option value="member">{t('org.sso.roleMember')}</option>
                  <option value="viewer">{t('org.sso.roleViewer')}</option>
                </select>
              </div>
            ) : null}
            <button
              type="submit"
              className="btn btn-primary align-self-start"
              disabled={update.isPending}
            >
              {update.isPending ? t('common.loading') : t('org.sso.save')}
            </button>
          </form>
        </div>
      </div>

      {isOwner && config.data.enabled ? (
        <div className="card">
          <div className="card-body">
            <h2 className="h6 mb-2">{t('org.sso.ownerIdentity')}</h2>
            {linkError && <FormMessage msg={{ kind: 'err', text: t('org.sso.ownerLinkFailed') }} />}
            <p className="text-secondary small">
              {user?.has_usable_password ? t('org.sso.ownerRecovery') : (
                <Link to="/forgot">{t('org.sso.ownerNeedsPassword')}</Link>
              )}
            </p>
            {pendingAction === 'link' || pendingAction === 'unlink' ? (
              <PasswordConfirmPanel state={passwordConfirm} />
            ) : (
              <button type="button" className="btn btn-outline-secondary"
                disabled={!user?.has_usable_password || (!config.data.owner_saml_uid && config.data.sso_paused)}
                onClick={() => {
                  setLinkError(false);
                  setRequireError(null);
                  setPendingAction(config.data.owner_saml_uid ? 'unlink' : 'link');
                }}>
                {config.data.owner_saml_uid ? t('org.sso.unlinkIdentity') : t('org.sso.linkIdentity')}
              </button>
            )}
          </div>
        </div>
      ) : null}

      {config.data.enabled ? (
        <div className="card">
          <div className="card-body d-flex flex-column gap-3">
            <div>
              <h2 className="h6 mb-2">{t('org.sso.requireTitle')}</h2>
              <p className="text-secondary small mb-0">{t('org.sso.requireIntro')}</p>
            </div>
            <FormMessage msg={requireMsg} />
            <div className="form-check form-switch">
              <input
                type="checkbox"
                className="form-check-input"
                id="sso-require"
                checked={pendingRequire ?? requireSso}
                disabled={!isOwner || confirmingRequire || update.isPending}
                onChange={(e) => onToggleRequire(e.target.checked)}
              />
              <label className="form-check-label" htmlFor="sso-require">
                {t('org.sso.requireLabel')}
              </label>
              {!isOwner ? (
                <div className="text-secondary small">{t('org.sso.requireOwnerOnly')}</div>
              ) : null}
            </div>
            {pendingRequire === true ? (
              <div className="small">
                <p className="mb-1">{t('org.sso.requireConsequencesIntro')}</p>
                <ul className="mb-0">
                  <li>{t('org.sso.requireConsequenceMembers')}</li>
                  <li>{t('org.sso.requireConsequencePasswords')}</li>
                  <li>{t('org.sso.requireConsequenceOwners')}</li>
                  <li>{t('org.sso.requireConsequenceInvitations')}</li>
                </ul>
              </div>
            ) : null}
            {pendingRequire === true && config.data.pending_invitations > 0 ? (
              <div className="alert alert-warning py-2 mb-0">
                {t('org.sso.requireRevokeWarning', { count: config.data.pending_invitations })}
              </div>
            ) : null}
            {pendingRequire !== null ? <PasswordConfirmPanel state={passwordConfirm} /> : null}
          </div>
        </div>
      ) : null}

      {config.data.enabled ? (
        <div className="card">
          <div className="card-body">
            <h2 className="h6 mb-1">{t('org.sso.shareTitle')}</h2>
            <p className="text-secondary small mb-2">{t('org.sso.shareHint')}</p>
            <div className="d-flex gap-2 align-items-center">
              <code className="flex-grow-1 text-break">{config.data.login_url}</code>
              <CopyButton text={config.data.login_url} />
            </div>
          </div>
        </div>
      ) : null}

      <div className="card">
        <div className="card-body">
          <h2 className="h6 mb-3">{t('org.sso.spTitle')}</h2>
          <dl className="mb-0">
            {spDetails.map(({ key, label, value }) => (
              <div key={key} className="mb-3">
                <dt className="small">{label}</dt>
                <dd className="d-flex gap-2 align-items-center mb-0">
                  <code className="flex-grow-1 text-break">{value}</code>
                  <CopyButton text={value} />
                </dd>
              </div>
            ))}
          </dl>
        </div>
      </div>
    </div>
  );
}
