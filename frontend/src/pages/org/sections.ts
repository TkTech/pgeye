import { lazy, type ComponentType } from 'react';
import type { TFunction } from 'i18next';
import type { OrganizationOut, PlanLimitsOut } from '@/lib/generated/models';

export interface OrgSection {
  slug: string;
  label: (t: TFunction) => string;
  Page: ComponentType;
  adminOnly?: boolean;
  upgrade?: (limits: PlanLimitsOut, t: TFunction) => { title: string; description: string } | undefined;
}

export const orgSections: OrgSection[] = [
  {
    slug: 'general', label: (t) => t('org.sections.general'),
    Page: lazy(() => import('./OrgGeneral')),
  },
  {
    slug: 'members', label: (t) => t('org.sections.members'),
    Page: lazy(() => import('./OrgMembers')),
  },
  {
    slug: 'invitations', label: (t) => t('org.sections.invitations'),
    Page: lazy(() => import('./OrgInvitations')),
    upgrade: (limits, t) => limits.max_users != null && limits.max_users <= 1
      ? { title: t('org.upgrade.invitationsTitle'), description: t('org.upgrade.invitationsBody') }
      : undefined,
  },
  {
    slug: 'activity', label: (t) => t('org.sections.activity'),
    Page: lazy(() => import('./OrgActivity')),
  },
  {
    slug: 'billing', label: (t) => t('org.sections.billing'), adminOnly: true,
    Page: lazy(() => import('./OrgBilling')),
  },
  {
    slug: 'notifications', label: (t) => t('org.sections.notifications'), adminOnly: true,
    Page: lazy(() => import('./OrgNotifications')),
    upgrade: (limits, t) => limits.notifications ? undefined
      : { title: t('org.upgrade.notificationsTitle'), description: t('org.upgrade.notificationsBody') },
  },
  {
    slug: 'sso', label: (t) => t('org.sections.sso'), adminOnly: true,
    Page: lazy(() => import('./OrgSSO')),
  },
];

export function canManageOrg(org: OrganizationOut) {
  return org.role === 'owner' || org.role === 'admin';
}

export function canOpenOrgSection(section: OrgSection, org: OrganizationOut) {
  return !section.adminOnly || canManageOrg(org);
}
