import { useState } from 'react';
import { useTranslation } from 'react-i18next';

import {
  useCreateInvitation,
  useGetCurrentOrg,
  useGetSsoConfig,
  useListInvitations,
  useResendInvitation,
  useRevokeInvitation,
} from '@/lib/generated/orgs/orgs';
import { FormMessage, type Message } from '@/components/common/FormMessage';
import { Spinner } from '@/components/common/Spinner';
import { errText } from '@/lib/errors';

const ROLES = ['admin', 'member', 'viewer'] as const;

export default function OrgInvitationsPage() {
  const { t } = useTranslation();
  const org = useGetCurrentOrg();
  const canManage = ['owner', 'admin'].includes(org.data?.role ?? '');
  const sso = useGetSsoConfig({ query: { enabled: canManage } });
  const invites = useListInvitations();
  const create = useCreateInvitation();
  const resend = useResendInvitation();
  const revoke = useRevokeInvitation();
  const [email, setEmail] = useState('');
  const [role, setRole] = useState<(typeof ROLES)[number]>('member');
  const [msg, setMsg] = useState<Message | null>(null);

  if (org.isError || invites.isError) {
    return (
      <p className="text-secondary small p-3 mb-0">
        {errText(org.error ?? invites.error, t('common.loadFailed'))}
      </p>
    );
  }
  if (!org.data) return <Spinner />;

  const ssoRequired = Boolean(sso.data?.require_sso);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setMsg(null);
    try {
      await create.mutateAsync({ data: { email, role } });
      setMsg({ kind: 'ok', text: t('org.invitations.sent') });
      setEmail('');
      invites.refetch();
    } catch (err) {
      setMsg({ kind: 'err', text: errText(err, t('common.actionFailed')) });
    }
  };

  const handle = async (fn: () => Promise<unknown>) => {
    setMsg(null);
    try {
      await fn();
      invites.refetch();
    } catch (err) {
      setMsg({ kind: 'err', text: errText(err, t('common.actionFailed')) });
    }
  };

  return (
    <div className="d-flex flex-column gap-4 pg-panel">
      {canManage && ssoRequired ? (
        <div className="alert alert-info py-2 mb-0">{t('org.invitations.ssoRequired')}</div>
      ) : null}
      {canManage && !ssoRequired ? (
        <div className="card">
          <div className="card-body">
            <form onSubmit={submit} className="d-flex flex-wrap gap-2 align-items-end">
              <div className="flex-grow-1" style={{ minWidth: 220 }}>
                <label className="form-label small" htmlFor="invite-email">
                  {t('org.invitations.newEmail')}
                </label>
                <input
                  id="invite-email"
                  type="email"
                  required
                  className="form-control form-control-sm"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                />
              </div>
              <div>
                <label className="form-label small" htmlFor="invite-role">
                  {t('org.invitations.newRole')}
                </label>
                <select
                  id="invite-role"
                  className="form-select form-select-sm"
                  value={role}
                  onChange={(e) => setRole(e.target.value as (typeof ROLES)[number])}
                >
                  {ROLES.map((r) => (
                    <option key={r} value={r}>
                      {r}
                    </option>
                  ))}
                </select>
              </div>
              <button type="submit" className="btn btn-primary btn-sm" disabled={create.isPending}>
                {create.isPending ? t('common.loading') : t('org.invitations.send')}
              </button>
            </form>
            <FormMessage msg={msg} className="mt-3" />
          </div>
        </div>
      ) : null}

      <div className="card">
        <div className="card-body">
          <h2 className="h6 mb-3">{t('org.invitations.pending')}</h2>
          {!invites.data ? (
            <Spinner />
          ) : invites.data.length === 0 ? (
            <div className="text-secondary">{t('org.invitations.empty')}</div>
          ) : (
            <table className="table align-middle">
              <caption className="visually-hidden">{t('org.captions.invitations')}</caption>
              <thead>
                <tr>
                  <th scope="col">{t('org.invitations.email')}</th>
                  <th scope="col">{t('org.members.role')}</th>
                  <th scope="col">{t('org.invitations.expires')}</th>
                  <th scope="col">
                    <span className="visually-hidden">{t('org.members.actions')}</span>
                  </th>
                </tr>
              </thead>
              <tbody>
                {invites.data.map((inv) => (
                  <tr key={inv.id}>
                    <th scope="row" className="fw-normal">
                      {inv.email}
                    </th>
                    <td className="text-capitalize">{inv.role}</td>
                    <td>{new Date(inv.expires_at).toLocaleString()}</td>
                    <td className="text-end">
                      {canManage ? (
                        <>
                          <button
                            type="button"
                            className="btn btn-sm btn-outline-secondary me-1"
                            disabled={resend.isPending}
                            onClick={() => handle(() => resend.mutateAsync({ invitationId: inv.id }))}
                          >
                            {t('org.invitations.resend')}
                          </button>
                          <button
                            type="button"
                            className="btn btn-sm btn-outline-danger"
                            disabled={revoke.isPending}
                            onClick={() => {
                              if (!window.confirm(t('org.invitations.revokeConfirm'))) return;
                              handle(() => revoke.mutateAsync({ invitationId: inv.id }));
                            }}
                          >
                            {t('org.invitations.revoke')}
                          </button>
                        </>
                      ) : null}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </div>
    </div>
  );
}
