import type { TFunction } from 'i18next';

import type { AuditEntryOut } from '@/lib/generated/models';

function text(value: unknown, fallback = '?'): string {
  return String(value ?? fallback);
}

export function renderAuditEntry(entry: AuditEntryOut, t: TFunction): string {
  const { action, target_label: label, metadata: meta } = entry;
  switch (action) {
    case 'target.created':
      return t('audit.target.created', { label });
    case 'target.token_rotated':
      return t('audit.target.tokenRotated', { label });
    case 'target.deleted':
      return t('audit.target.deleted', { label });
    case 'org.updated': {
      const fields = meta?.fields;
      return Array.isArray(fields) && fields.length
        ? t('audit.org.updatedFields', { fields: fields.join(', ') })
        : t('audit.org.updated');
    }
    case 'org.deleted':
      return t('audit.org.deleted', { label });
    case 'org.transferred':
      return t('audit.org.transferred', { label });
    case 'member.invited':
      return meta?.role
        ? t('audit.member.invited', { label, role: text(meta.role) })
        : t('audit.member.invitedDefault', { label });
    case 'member.removed':
      return t('audit.member.removed', { label });
    case 'member.role_changed':
      return t('audit.member.roleChanged', {
        label, oldRole: text(meta?.old_role), newRole: text(meta?.new_role),
      });
    case 'invitation.resent':
      return t('audit.invitation.resent', { label });
    case 'invitation.revoked':
      return t('audit.invitation.revoked', { label });
    case 'invitation.accepted':
      return meta?.role
        ? t('audit.invitation.acceptedRole', { label, role: text(meta.role) })
        : t('audit.invitation.accepted', { label });
    case 'advisor.finding_ignored': {
      const rule = text(meta?.rule_key, t('audit.advisor.genericCheck'));
      const subject = text(meta?.subject, '');
      const reason = text(meta?.reason, '');
      if (subject && reason) return t('audit.advisor.ignoredSubjectReason', { rule, subject, reason });
      if (subject) return t('audit.advisor.ignoredSubject', { rule, subject });
      if (reason) return t('audit.advisor.ignoredReason', { rule, reason });
      return t('audit.advisor.ignored', { rule });
    }
    case 'advisor.finding_unignored': {
      const rule = text(meta?.rule_key, t('audit.advisor.genericCheck'));
      return meta?.subject
        ? t('audit.advisor.unignoredSubject', { rule, subject: text(meta.subject) })
        : t('audit.advisor.unignored', { rule });
    }
    case 'advisor.rule_updated':
      return meta?.target_scope && meta.target_scope !== 'organization'
        ? t('audit.advisor.updatedServer', { label })
        : t('audit.advisor.updated', { label });
    case 'notification.channel_created':
      return meta?.backend
        ? t('audit.notification.createdBackend', { label, backend: text(meta.backend) })
        : t('audit.notification.created', { label });
    case 'notification.channel_updated': {
      const fields = meta?.changed;
      return Array.isArray(fields) && fields.length
        ? t('audit.notification.updatedFields', { label, fields: fields.join(', ') })
        : t('audit.notification.updated', { label });
    }
    case 'notification.channel_deleted':
      return t('audit.notification.deleted', { label });
    case 'notification.channel_tested':
      return t('audit.notification.tested', { label });
    case 'org.created':
      return t('audit.org.created', { label });
    case 'plan.changed':
      return t('audit.plan.changed', {
        previous: text(meta?.previous_plan), current: text(meta?.new_plan),
      });
    case 'target.disabled_by_plan':
      return t('audit.target.disabled', { label });
    case 'target.enabled_by_plan':
      return t('audit.target.enabled', { label });
    case 'billing.checkout_started':
      return meta?.period
        ? t('audit.billing.checkoutPeriod', { period: text(meta.period) })
        : t('audit.billing.checkout');
    case 'billing.subscription_started':
      return t('audit.billing.started');
    case 'billing.subscription_updated':
      return meta?.status
        ? t('audit.billing.updatedStatus', { status: text(meta.status) })
        : t('audit.billing.updated');
    case 'billing.subscription_ended':
      return t('audit.billing.ended');
    case 'billing.payment_failed':
      return t('audit.billing.paymentFailed');
    case 'sso.enabled':
      return meta?.idp_entity_id
        ? t('audit.sso.enabledIdp', { idp: text(meta.idp_entity_id) })
        : t('audit.sso.enabled');
    case 'sso.disabled':
      return t('audit.sso.disabled');
    case 'sso.enforcement_enabled': {
      const count = Number(meta?.revoked_invitations ?? 0);
      return count > 0 ? t('audit.sso.revoked', { count }) : t('audit.sso.required');
    }
    case 'sso.enforcement_disabled':
      return t('audit.sso.relaxed');
    case 'sso.domain_check_failed':
      return t('audit.sso.domainFailed', { domain: text(meta?.label, label) });
    case 'sso.domain_check_recovered':
      return t('audit.sso.domainRecovered', { domain: text(meta?.label, label) });
    case 'domain.added':
      return t('audit.domain.added', { label });
    case 'domain.removed':
      return t('audit.domain.removed', { label });
    case 'domain.verified':
      return t('audit.domain.verified', { label });
    case 'domain.unverified':
      return t('audit.domain.unverified', { label });
    case 'member.joined_via_sso':
      return meta?.role
        ? t('audit.member.joinedRole', { label, role: text(meta.role) })
        : t('audit.member.joined', { label });
    case 'auth.login':
      return meta?.method
        ? t('audit.auth.loginMethod', { method: text(meta.method) })
        : t('audit.auth.login');
    case 'auth.login_failed':
      return t('audit.auth.loginFailed');
    case 'auth.signup':
      return t('audit.auth.signup');
    case 'auth.password_changed':
      return t('audit.auth.passwordChanged');
    case 'auth.password_reset':
      return t('audit.auth.passwordReset');
    case 'auth.email_changed':
      return t('audit.auth.emailChanged', { from: text(meta?.from_email), to: text(meta?.to_email) });
    case 'auth.mfa_added':
      return meta?.authenticator_type === 'recovery_codes'
        ? t('audit.auth.recoveryGenerated')
        : t('audit.auth.mfaAdded');
    case 'auth.mfa_removed':
      return t('audit.auth.mfaRemoved');
    case 'auth.mfa_reset':
      return t('audit.auth.mfaReset');
    case 'auth.social_connected':
      return t('audit.auth.socialConnected', { provider: text(meta?.provider) });
    case 'auth.social_disconnected':
      return t('audit.auth.socialDisconnected', { provider: text(meta?.provider) });
    case 'billing.quantity_changed':
      return t('audit.billing.quantityChanged', {
        previous: text(meta?.previous_quantity), current: text(meta?.new_quantity),
      });
    default:
      return label ? t('audit.unknownAction', { action, label }) : action;
  }
}
