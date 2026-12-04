import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Check, Minus } from 'lucide-react';

import {
  useGetCurrentOrg,
  useListMembers,
  useListRolePermissions,
  useRemoveMember,
  useTransferOwnership,
  useUpdateMemberRole,
} from '@/lib/generated/orgs/orgs';
import type { MemberOut } from '@/lib/generated/models';
import { useAuth } from '@/contexts/AuthContext';
import { usePasswordConfirm } from '@/components/security/usePasswordConfirm';
import { PasswordConfirmPanel } from '@/components/security/PasswordConfirm';
import { DataTable, type Column } from '@/components/common/DataTable';
import { FormMessage, type Message } from '@/components/common/FormMessage';
import { RetryMessage } from '@/components/common/RetryMessage';
import { Spinner } from '@/components/common/Spinner';
import { StatusBadge } from '@/components/common/StatusBadge';
import { oneOf } from '@/lib/i18nKeys';

const PERMISSION_KEYS = [
  'org_delete', 'org_transfer', 'org_edit', 'member_invite', 'member_remove',
  'member_change_role', 'target_create', 'target_delete', 'target_rotate_token',
  'telemetry_view', 'audit_view', 'billing_manage', 'sso_manage',
  'advisor_manage', 'alert_manage',
] as const;
import { errText } from '@/lib/errors';
import { fmtRelative } from '@/lib/format';

const ASSIGNABLE_ROLES = ['admin', 'member', 'viewer'] as const;

export default function OrgMembersPage() {
  const { t } = useTranslation();
  const { user, refetch: refetchAuth } = useAuth();
  const members = useListMembers();
  const org = useGetCurrentOrg();
  const updateRole = useUpdateMemberRole();
  const remove = useRemoveMember();
  const transfer = useTransferOwnership();
  const [err, setErr] = useState<Message | null>(null);
  const fail = (e: unknown): Message => ({
    kind: 'err',
    text: errText(e, t('common.actionFailed')),
  });
  const transferReauth = usePasswordConfirm((e) => setErr(fail(e)));

  if (!members.data || !org.data) {
    if (org.isError || members.isError) {
      const retry = () => {
        if (members.isError) void members.refetch();
        if (org.isError) void org.refetch();
      };
      return <RetryMessage text={t('org.members.loadFailed')} onRetry={retry} />;
    }
    return <Spinner />;
  }

  const rows = members.data;
  const myRole = org.data.role;
  const canManageRoles = ['owner', 'admin'].includes(myRole);
  const canTransfer = myRole === 'owner';
  const ownerCount = rows.filter((m) => m.role === 'owner').length;

  const handle = async (fn: () => Promise<unknown>) => {
    setErr(null);
    try {
      await fn();
      members.refetch();
      refetchAuth();
    } catch (e) {
      setErr(fail(e));
    }
  };

  const doTransfer = (membershipId: string) => {
    if (!window.confirm(t('org.members.transferConfirm'))) return;
    setErr(null);
    transferReauth.run(async () => {
      await transfer.mutateAsync({ data: { new_owner_membership_id: membershipId } });
      members.refetch();
      refetchAuth();
    });
  };

  const columns: Column<MemberOut>[] = [
    {
      id: 'member',
      header: t('org.members.member'),
      cell: (m) => {
        const isMe = m.user_id === user?.id;
        return (
          <div>
            <span className="fw-medium">{m.email}</span>{' '}
            {isMe ? <StatusBadge>{t('org.members.you')}</StatusBadge> : null}
            {m.full_name ? <div className="text-secondary small">{m.full_name}</div> : null}
          </div>
        );
      },
    },
    {
      id: 'role',
      header: t('org.members.role'),
      width: 150,
      cell: (m) => {
        const isMe = m.user_id === user?.id;
        return (
          <select
            className="form-select form-select-sm text-capitalize w-100"
            aria-label={t('org.members.roleFor', { email: m.email })}
            value={m.role}
            disabled={updateRole.isPending || isMe || !canManageRoles}
            onChange={(e) =>
              handle(() =>
                updateRole.mutateAsync({ membershipId: m.id, data: { role: e.target.value } }),
              )
            }
          >
            {(m.role === 'owner'
              ? (['owner', ...ASSIGNABLE_ROLES] as const)
              : ASSIGNABLE_ROLES
            ).map((r) => (
              <option key={r} value={r} disabled={r === 'owner'}>
                {r}
              </option>
            ))}
          </select>
        );
      },
    },
    {
      id: 'mfa',
      header: t('org.members.mfa'),
      width: 90,
      cell: (m) =>
        m.mfa_enabled ? (
          <StatusBadge tone="success">{t('org.members.mfaOn')}</StatusBadge>
        ) : (
          <StatusBadge>{t('org.members.mfaOff')}</StatusBadge>
        ),
    },
    {
      id: 'verified',
      header: t('org.members.verified'),
      width: 100,
      cell: (m) =>
        m.email_verified ? (
          <Check
            size={16}
            className="text-success"
            role="img"
            aria-label={t('org.members.verifiedYes')}
          />
        ) : (
          <StatusBadge tone="warning">{t('org.members.verifiedNo')}</StatusBadge>
        ),
    },
    {
      id: 'joined',
      header: t('org.members.joined'),
      width: 130,
      cell: (m) => <span className="text-secondary small">{fmtRelative(m.created_at)}</span>,
    },
    {
      id: 'actions',
      header: t('org.members.actions'),
      width: 210,
      cell: (m) => {
        const isMe = m.user_id === user?.id;
        const isLastOwner = m.role === 'owner' && ownerCount === 1;
        return (
          <div className="text-end">
            {canTransfer && !isMe && m.role !== 'owner' ? (
              <button
                type="button"
                className="btn btn-sm btn-outline-secondary me-1"
                disabled={transfer.isPending}
                onClick={() => doTransfer(m.id)}
              >
                {t('org.members.transfer')}
              </button>
            ) : null}
            {(canManageRoles || isMe) && !isLastOwner ? (
              <button
                type="button"
                className="btn btn-sm btn-outline-danger"
                disabled={remove.isPending}
                onClick={() => {
                  if (!window.confirm(t('org.members.removeConfirm'))) return;
                  handle(() => remove.mutateAsync({ membershipId: m.id }));
                }}
              >
                {isMe ? t('org.members.selfLeave') : t('org.members.remove')}
              </button>
            ) : null}
          </div>
        );
      },
    },
  ];

  return (
    <div className="d-flex flex-column gap-4">
      <FormMessage msg={err} />
      {transferReauth.needsPassword ? <PasswordConfirmPanel state={transferReauth} /> : null}
      <div className="card" style={{ maxHeight: '60vh' }}>
        <DataTable<MemberOut>
          rows={rows}
          columns={canManageRoles ? columns : columns.filter((c) => c.id !== 'mfa' && c.id !== 'verified')}
          rowKey={(m) => m.id}
          isLoading={members.isLoading}
          caption={t('org.captions.members')}
        />
      </div>
      <RolePermissionsCard />
    </div>
  );
}

function RolePermissionsCard() {
  const { t } = useTranslation();
  const roles = useListRolePermissions();
  if (!roles.data) return null;
  const { roles: roleList, permissions, grants } = roles.data;
  return (
    <div className="card">
      <div className="card-body">
        <h2 className="h6 mb-1">{t('org.permissions.title')}</h2>
        <p className="text-secondary small mb-3">{t('org.permissions.subtitle')}</p>
        <div className="table-responsive">
          <table className="table table-sm align-middle mb-0 w-auto">
            <caption className="visually-hidden">{t('org.captions.permissions')}</caption>
            <thead>
              <tr>
                <th scope="col">{t('org.permissions.capability')}</th>
                {roleList.map((r) => (
                  <th key={r} scope="col" className="text-center text-capitalize">
                    {r}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {permissions.map((p) => (
                <tr key={p}>
                  <th scope="row" className="fw-normal">
                    {t(`org.permissions.labels.${oneOf(p.replaceAll('.', '_'), PERMISSION_KEYS, 'org_edit')}`)}
                  </th>
                  {roleList.map((r) => (
                    <td key={r} className="text-center">
                      {grants[r]?.includes(p) ? (
                        <Check
                          size={14}
                          className="text-success"
                          role="img"
                          aria-label={t('org.permissions.granted')}
                        />
                      ) : (
                        <Minus
                          size={14}
                          className="text-secondary opacity-50"
                          role="img"
                          aria-label={t('org.permissions.notGranted')}
                        />
                      )}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
