import { useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { Trans, useTranslation } from 'react-i18next';
import { AlertCircle, CheckCircle2, Plus, Send, Trash2 } from 'lucide-react';

import {
  useCreateNotificationChannel,
  useDeleteNotificationChannel,
  useListNotificationBackends,
  useListNotificationChannels,
  useTestNotificationChannel,
  useUpdateNotificationChannel,
} from '@/lib/generated/notifications/notifications';
import { useListAdvisorRules } from '@/lib/generated/advisors/advisors';
import { useListTargets } from '@/lib/generated/targets/targets';
import type { ChannelOut } from '@/lib/generated/models';
import { isNotificationSchema, type JsonSchema } from '@/lib/notificationSchema';
import { SchemaForm } from '@/components/common/SchemaForm';
import { EmptyState } from '@/components/common/EmptyState';
import { FormMessage, type Message } from '@/components/common/FormMessage';
import { Spinner } from '@/components/common/Spinner';
import { oneOf } from '@/lib/i18nKeys';
import { StatusBadge } from '@/components/common/StatusBadge';
import { errText } from '@/lib/errors';

const LEVELS = ['alarm', 'suggestion', 'info'] as const;

type Draft = {
  name: string;
  backend: string;
  config: Record<string, unknown>;
  min_level: string;
  rule_keys: string[];
  target_ids: string[];
  notify_on_resolve: boolean;
  enabled: boolean;
};

export default function OrgNotificationsPage() {
  const { t } = useTranslation();
  const backends = useListNotificationBackends();
  const channels = useListNotificationChannels();
  const rules = useListAdvisorRules();
  const targets = useListTargets();

  const create = useCreateNotificationChannel();
  const update = useUpdateNotificationChannel();
  const remove = useDeleteNotificationChannel();
  const test = useTestNotificationChannel();

  const [draft, setDraft] = useState<Draft | null>(null);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [msg, setMsg] = useState<Message | null>(null);
  const [testing, setTesting] = useState<string | null>(null);

  const backendList = useMemo(() => backends.data ?? [], [backends.data]);
  const schemaFor = useMemo(() => {
    const schemas = new Map<string, JsonSchema>();
    for (const backend of backendList) {
      if (isNotificationSchema(backend.config_schema)) schemas.set(backend.key, backend.config_schema);
    }
    return schemas;
  }, [backendList]);

  const draftSchema = draft ? schemaFor.get(draft.backend) : undefined;
  if (backends.isError || channels.isError) {
    return (
      <p className="text-secondary small p-3 mb-0">
        {errText(backends.error ?? channels.error, t('common.loadFailed'))}
      </p>
    );
  }
  if (!backends.data || !channels.data) {
    return <Spinner />;
  }

  const startCreate = () => {
    const first = backendList[0];
    setEditingId(null);
    setMsg(null);
    setDraft({
      name: '',
      backend: first?.key ?? '',
      config: {},
      min_level: 'alarm',
      rule_keys: [],
      target_ids: [],
      notify_on_resolve: true,
      enabled: true,
    });
  };

  const startEdit = (channel: ChannelOut) => {
    setEditingId(channel.id);
    setMsg(null);
    setDraft({
      name: channel.name,
      backend: channel.backend,
      config: { ...(channel.config as Record<string, unknown>) },
      min_level: channel.min_level,
      rule_keys: channel.rule_keys ?? [],
      target_ids: channel.target_ids ?? [],
      notify_on_resolve: channel.notify_on_resolve,
      enabled: channel.enabled,
    });
  };

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!draft) return;
    setMsg(null);
    try {
      if (editingId) {
        await update.mutateAsync({ channelId: editingId, data: draft });
      } else {
        await create.mutateAsync({ data: draft });
      }
      await channels.refetch();
      setDraft(null);
      setEditingId(null);
      setMsg({ kind: 'ok', text: t('notifications.saved') });
    } catch (err) {
      setMsg({ kind: 'err', text: errText(err, t('common.saveFailed')) });
    }
  };

  const onDelete = async (channel: ChannelOut) => {
    if (!window.confirm(t('notifications.confirmDelete', { name: channel.name }))) return;
    try {
      await remove.mutateAsync({ channelId: channel.id });
      await channels.refetch();
    } catch (err) {
      setMsg({ kind: 'err', text: errText(err, t('common.actionFailed')) });
    }
  };

  const onTest = async (channel: ChannelOut) => {
    setTesting(channel.id);
    setMsg(null);
    try {
      const result = await test.mutateAsync({ channelId: channel.id });
      setMsg(
        result.ok
          ? { kind: 'ok', text: t('notifications.testSent', { name: channel.name }) }
          : { kind: 'err', text: result.detail || t('notifications.testFailed') },
      );
      await channels.refetch();
    } catch (err) {
      setMsg({ kind: 'err', text: errText(err, t('notifications.testFailed')) });
    } finally {
      setTesting(null);
    }
  };

  return (
    <div className="d-flex flex-column gap-4 pg-panel">
      <FormMessage msg={msg} />

      <div className="card">
        <div className="card-body">
          <h2 className="h6 mb-1">{t('notifications.title')}</h2>
          <p className="text-secondary small mb-3">
            <Trans i18nKey="notifications.description">
              Send findings to a Slack, Discord or PagerDuty destination shared by your team.
              Personal email is configured on{' '}
              <Link to="/profile#notifications">your own profile</Link>.
            </Trans>
          </p>

          {channels.data.length === 0 && !draft ? (
            <EmptyState
              title={t('notifications.empty.title')}
              body={t('notifications.empty.body')}
              action={
                <button type="button" className="btn btn-primary btn-sm" onClick={startCreate}>
                  <Plus size={14} className="me-1" aria-hidden="true" />
                  {t('notifications.addChannel')}
                </button>
              }
            />
          ) : null}

          {channels.data.length > 0 ? (
            <div className="table-responsive">
              <table className="table align-middle">
                <caption className="visually-hidden">{t('org.captions.notifications')}</caption>
                <thead>
                  <tr>
                    <th scope="col">{t('notifications.cols.name')}</th>
                    <th scope="col">{t('notifications.cols.type')}</th>
                    <th scope="col">{t('notifications.cols.sends')}</th>
                    <th scope="col">{t('notifications.cols.status')}</th>
                    <th scope="col" className="text-end">
                      <span className="visually-hidden">{t('notifications.cols.actions')}</span>
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {channels.data.map((channel) => (
                    <tr key={channel.id}>
                      <td>
                        <button
                          type="button"
                          className="btn btn-link p-0 text-start"
                          onClick={() => startEdit(channel)}
                        >
                          {channel.name}
                        </button>
                        {!channel.enabled ? (
                          <StatusBadge className="ms-2">{t('notifications.disabled')}</StatusBadge>
                        ) : null}
                      </td>
                      <td>{channel.backend_label}</td>
                      <td className="small text-secondary">
                        {t(`notifications.minLevel.${oneOf(channel.min_level, LEVELS, 'info')}`)}
                        {channel.rule_keys.length > 0
                          ? ` - ${t('notifications.nRules', { count: channel.rule_keys.length })}`
                          : null}
                      </td>
                      <td className="small">
                        {channel.last_error ? (
                          <span className="text-danger d-inline-flex align-items-center gap-1">
                            <AlertCircle size={14} aria-hidden="true" />
                            {t('notifications.lastFailed')}
                          </span>
                        ) : channel.last_success_at ? (
                          <span className="text-success d-inline-flex align-items-center gap-1">
                            <CheckCircle2
                              size={14}
                              role="img"
                              aria-label={t('notifications.lastSucceeded')}
                            />
                            {new Date(channel.last_success_at).toLocaleDateString()}
                          </span>
                        ) : (
                          <span className="text-secondary">{t('notifications.neverSent')}</span>
                        )}
                      </td>
                      <td className="text-end">
                        <button
                          type="button"
                          className="btn btn-sm btn-outline-secondary me-1"
                          disabled={testing === channel.id}
                          onClick={() => onTest(channel)}
                          aria-label={t('notifications.sendTest')}
                        >
                          <Send size={14} aria-hidden="true" />
                          <span className="ms-1 d-none d-lg-inline">
                            {t('notifications.sendTest')}
                          </span>
                        </button>
                        <button
                          type="button"
                          className="btn btn-sm btn-outline-danger"
                          onClick={() => onDelete(channel)}
                          aria-label={t('notifications.delete')}
                        >
                          <Trash2 size={14} aria-hidden="true" />
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : null}

          {!draft && channels.data.length > 0 ? (
            <button type="button" className="btn btn-outline-primary btn-sm" onClick={startCreate}>
              <Plus size={14} className="me-1" aria-hidden="true" />
              {t('notifications.addChannel')}
            </button>
          ) : null}
        </div>
      </div>

      {draft ? (
        <form onSubmit={submit} className="card">
          <div className="card-body">
            <h2 className="h6 mb-3">
              {editingId ? t('notifications.editChannel') : t('notifications.newChannel')}
            </h2>

            <div className="mb-3">
              <label className="form-label" htmlFor="channel-name">
                {t('notifications.cols.name')}
              </label>
              <input
                id="channel-name"
                className="form-control"
                value={draft.name}
                required
                maxLength={100}
                onChange={(e) => setDraft({ ...draft, name: e.target.value })}
              />
            </div>

            <div className="mb-3">
              <label className="form-label" htmlFor="channel-backend">
                {t('notifications.cols.type')}
              </label>
              <select
                id="channel-backend"
                className="form-select"
                value={draft.backend}
                disabled={Boolean(editingId)}
                onChange={(e) => setDraft({ ...draft, backend: e.target.value, config: {} })}
              >
                {backendList.map((b) => (
                  <option key={b.key} value={b.key}>
                    {b.label}
                  </option>
                ))}
              </select>
              <div className="form-text">
                {backendList.find((b) => b.key === draft.backend)?.description}
              </div>
            </div>

            {draftSchema ? (
              <SchemaForm
                schema={draftSchema}
                value={draft.config}
                onChange={(config) => setDraft({ ...draft, config })}
                idPrefix="channel-config"
              />
            ) : null}

            <hr />

            <div className="mb-3">
              <label className="form-label" htmlFor="channel-level">
                {t('notifications.sendWhen')}
              </label>
              <select
                id="channel-level"
                className="form-select"
                value={draft.min_level}
                onChange={(e) => setDraft({ ...draft, min_level: e.target.value })}
              >
                {LEVELS.map((level) => (
                  <option key={level} value={level}>
                    {t(`notifications.minLevel.${level}`)}
                  </option>
                ))}
              </select>
            </div>

            <div className="mb-3">
              <label className="form-label" htmlFor="channel-targets">
                {t('notifications.servers')}
              </label>
              <select
                id="channel-targets"
                className="form-select"
                multiple
                size={4}
                value={draft.target_ids}
                onChange={(e) =>
                  setDraft({
                    ...draft,
                    target_ids: Array.from(e.target.selectedOptions, (o) => o.value),
                  })
                }
              >
                {(targets.data ?? []).map((target) => (
                  <option key={target.id} value={target.id}>
                    {target.name}
                  </option>
                ))}
              </select>
              <div className="form-text">{t('notifications.serversHint')}</div>
            </div>

            <div className="mb-3">
              <label className="form-label" htmlFor="channel-rules">
                {t('notifications.checks')}
              </label>
              <select
                id="channel-rules"
                className="form-select"
                multiple
                size={6}
                value={draft.rule_keys}
                onChange={(e) =>
                  setDraft({
                    ...draft,
                    rule_keys: Array.from(e.target.selectedOptions, (o) => o.value),
                  })
                }
              >
                {(rules.data ?? []).map((rule) => (
                  <option key={rule.key} value={rule.key}>
                    {rule.title}
                  </option>
                ))}
              </select>
              <div className="form-text">{t('notifications.checksHint')}</div>
            </div>

            <div className="form-check mb-2">
              <input
                className="form-check-input"
                type="checkbox"
                id="channel-resolve"
                checked={draft.notify_on_resolve}
                onChange={(e) => setDraft({ ...draft, notify_on_resolve: e.target.checked })}
              />
              <label className="form-check-label" htmlFor="channel-resolve">
                {t('notifications.notifyOnResolve')}
              </label>
            </div>

            <div className="form-check mb-3">
              <input
                className="form-check-input"
                type="checkbox"
                id="channel-enabled"
                checked={draft.enabled}
                onChange={(e) => setDraft({ ...draft, enabled: e.target.checked })}
              />
              <label className="form-check-label" htmlFor="channel-enabled">
                {t('notifications.enabled')}
              </label>
            </div>

            <div className="d-flex gap-2">
              <button
                type="submit"
                className="btn btn-primary btn-sm"
                disabled={create.isPending || update.isPending}
              >
                {t('common.save')}
              </button>
              <button
                type="button"
                className="btn btn-outline-secondary btn-sm"
                onClick={() => {
                  setDraft(null);
                  setEditingId(null);
                }}
              >
                {t('common.cancel')}
              </button>
            </div>
          </div>
        </form>
      ) : null}
    </div>
  );
}
