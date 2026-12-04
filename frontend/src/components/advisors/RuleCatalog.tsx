import { useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';

import { oneOf } from '@/lib/i18nKeys';

import { ChevronDown, ChevronRight } from 'lucide-react';

import { CATEGORIES } from './vocab';

import { useGetCurrentOrg } from '@/lib/generated/orgs/orgs';
import { RetryMessage } from '@/components/common/RetryMessage';
import { FormMessage } from '@/components/common/FormMessage';
import { errText } from '@/lib/errors';
import { useGetAdvisorRuleEvidence, useListRuleRunStates, useUpdateAdvisorRule, useListAdvisorRules } from '@/lib/generated/advisors/advisors';
import type { RuleOut } from '@/lib/generated/models';
import { LevelBadge } from '@/components/advisors/LevelBadge';
import { DefinitionTable, type Definition } from '@/components/common/DefinitionTable';
import { DetailCard } from '@/components/common/DetailCard';
import { Spinner } from '@/components/common/Spinner';
import { StatusBadge } from '@/components/common/StatusBadge';

export function RuleCatalog({ targetId }: { targetId?: string | undefined }) {
  const { t } = useTranslation();
  const rules = useListAdvisorRules({ ...(targetId && { target_id: targetId }) });
  const [expanded, setExpanded] = useState<string | null>(null);

  const runs = useListRuleRunStates(targetId ?? '', { query: { enabled: Boolean(targetId) } });
  const org = useGetCurrentOrg();
  const byCategory = useMemo(() => {
    const groups = new Map<string, RuleOut[]>();
    for (const rule of rules.data ?? []) {
      const list = groups.get(rule.category) ?? [];
      list.push(rule);
      groups.set(rule.category, list);
    }
    return [...groups.entries()];
  }, [rules.data]);

  if (rules.isLoading) return <Spinner ariaLabel={t('common.loading')} />;

  if (rules.isError) return <RetryMessage text={t('advisor.loadFailed.title')} onRetry={() => void rules.refetch()} />;
  const total = rules.data?.length ?? 0;
  const active = (rules.data ?? []).filter((r) => r.enabled).length;

  function runLabel(key: string) {
    const run = runs.data?.find(state => state.rule_key === key);
    if (!run) return t('advisor.noRun');
    return [run.last_status, run.last_error, run.last_usable_at && t('advisor.lastUsable', { time: new Date(run.last_usable_at).toLocaleString() }), run.last_run_at && new Date(run.last_run_at).toLocaleString()]
      .filter(Boolean).join(' · ');
  }

  return (
    <>
      <p className="text-secondary small">
        {t('advisor.catalog.intro', { active, total })}
      </p>

      {byCategory.map(([category, group]) => (
        <div className="mb-4" key={category}>
          <div className="small fw-medium text-secondary text-uppercase mb-2">
            {t(`advisor.category.${oneOf(category, CATEGORIES, 'health')}`)}
          </div>
          <div className="d-flex flex-column gap-1">
            {group.map((rule) => (
              <DetailCard bodyClassName="p-0" key={rule.key}>
                <button
                  type="button"
                  className="btn w-100 text-start d-flex align-items-center gap-2 p-3"
                  onClick={() => setExpanded(expanded === rule.key ? null : rule.key)}
                  aria-expanded={expanded === rule.key}
                >
                  {expanded === rule.key ? (
                    <ChevronDown size={16} className="text-secondary flex-shrink-0" />
                  ) : (
                    <ChevronRight size={16} className="text-secondary flex-shrink-0" />
                  )}
                  <LevelBadge level={rule.level} />
                  <span className={`flex-grow-1 ${rule.enabled ? '' : 'text-secondary'}`}>
                    {rule.title}
                  </span>
                  {(rule.open_findings ?? 0) > 0 ? (
                    <StatusBadge tone="secondary">
                      {t('advisor.catalog.openCount', { count: rule.open_findings })}
                    </StatusBadge>
                  ) : null}
                  {!rule.enabled ? (
                    <StatusBadge tone="secondary">{t('advisor.catalog.off')}</StatusBadge>
                  ) : null}
                </button>

                {expanded === rule.key ? (
                  <div className="border-top px-3 py-3">
                    <p className="small mb-3">{rule.description}</p>
                    <RuleDetails rule={rule} />
                    {targetId && <RuleEvidence targetId={targetId} ruleKey={rule.key} />}
                    {rule.unavailable_reason && <p className="small my-2">{rule.unavailable_reason}</p>}
                    {targetId && <p className="small my-2">
                      {runs.isError ? t('advisor.loadFailed.title') : runLabel(rule.key)}
                    </p>}
                    {org.data && org.data.role !== 'viewer' && !rule.unavailable_reason ?
                      <RuleEditor rule={rule} targetId={targetId} onSaved={() => void rules.refetch()} /> : null}
                  </div>
                ) : null}
              </DetailCard>
            ))}
          </div>
        </div>
      ))}
    </>
  );
}

function RuleDetails({ rule }: { rule: RuleOut }) {
  const { t } = useTranslation();
  const params = Object.entries(rule.params ?? {});

  const rows: Definition[] = [
    {
      id: 'cadence',
      term: t('advisor.catalog.runsEvery'),
      value:
        rule.cadence_seconds < 3600
          ? t('advisor.catalog.minutes', { count: Math.round(rule.cadence_seconds / 60) })
          : rule.cadence_seconds < 86400
            ? t('advisor.catalog.hours', { count: Math.round(rule.cadence_seconds / 3600) })
            : t('advisor.catalog.days', { count: Math.round(rule.cadence_seconds / 86400) }),
    },
  ];

  if (rule.min_history_minutes > 0) {
    rows.push({
      id: 'history',
      term: t('advisor.catalog.needsHistory'),
      value: t('advisor.catalog.days', {
        count: Math.round(rule.min_history_minutes / (60 * 24)),
      }),
    });
  }

  if (params.length > 0) {
    rows.push({
      id: 'thresholds',
      term: t('advisor.catalog.thresholds'),
      value: params.map(([key, value]) => (
        <div key={key}>
          <span className="text-secondary">{labelFor(key, rule)}:</span> {String(value)}
        </div>
      )),
    });
  }

  rows.push({ id: 'key', term: t('advisor.catalog.ruleKey'), value: <code>{rule.key}</code> });

  return (
    <DefinitionTable
      caption={t('advisor.catalog.detailsCaption', { rule: rule.title })}
      rows={rows}
      termWidth="33%"
      className="small"
    />
  );
}

function labelFor(key: string, rule: RuleOut): string {
  const schema = rule.params_schema as { properties?: Record<string, { title?: string }> };
  return schema?.properties?.[key]?.title ?? key;
}

type RuleEditorProps = {
  rule: RuleOut;
  targetId?: string | undefined;
  onSaved: () => void;
};

function RuleEditor({ rule, targetId, onSaved }: RuleEditorProps) {
  const { t } = useTranslation();
  const update = useUpdateAdvisorRule();
  const scope = rule.overrides as {
    enabled?: boolean | null;
    level?: string;
    params?: Record<string, number>;
  };
  const [editing, setEditing] = useState(false);
  const [enabled, setEnabled] = useState('');
  const [level, setLevel] = useState('');
  const [values, setValues] = useState<Record<string, string>>({});

  function edit() {
    setEnabled(String(scope.enabled ?? ''));
    setLevel(scope.level ?? '');
    setValues(Object.fromEntries(
      Object.entries(scope.params ?? {}).map(([key, value]) => [key, String(value)]),
    ));
    update.reset();
    setEditing(true);
  }

  function save(event: React.FormEvent) {
    event.preventDefault();
    const params = Object.fromEntries(
      Object.entries(values).filter(([, value]) => value !== '').map(([key, value]) => [key, Number(value)]),
    );
    update.mutate({
      ruleKey: rule.key,
      params: { ...(targetId && { target_id: targetId }) },
      data: { enabled: enabled === '' ? null : enabled === 'true', level: level || null, params },
    }, { onSuccess: () => { setEditing(false); onSaved(); } });
  }

  if (!editing) {
    return (
      <button type="button" className="btn btn-sm btn-outline-secondary" onClick={edit}>
        {t('advisor.editRule')}
      </button>
    );
  }

  return (
    <form className="d-grid gap-2 mt-2" onSubmit={save}>
      <label>
        {t('advisor.enabled')}
        <select aria-label={t('advisor.enabled')} className="form-select form-select-sm"
          value={enabled} onChange={e => setEnabled(e.target.value)}>
          <option value="">{t('advisor.inherit')}</option>
          <option value="true">{t('advisor.enabled')}</option>
          <option value="false">{t('advisor.catalog.off')}</option>
        </select>
      </label>
      <label>
        {t('advisor.severity')}
        <select aria-label={t('advisor.severity')} className="form-select form-select-sm"
          value={level} onChange={e => setLevel(e.target.value)}>
          <option value="">{t('advisor.inherit')}</option>
          {(['alarm', 'suggestion', 'info'] as const).map(item => (
            <option key={item} value={item}>{t(`advisor.level.${item}`)}</option>
          ))}
        </select>
      </label>
      {Object.entries(rule.params).map(([key, value]) => (
        <label key={key}>
          {labelFor(key, rule)}
          <input aria-label={labelFor(key, rule)} className="form-control form-control-sm"
            type="number" step="any" placeholder={String(value)} value={values[key] ?? ''}
            onChange={e => setValues({ ...values, [key]: e.target.value })} />
        </label>
      ))}
      {update.isError && <FormMessage msg={{ kind: 'err', text: errText(update.error, t('common.actionFailed')) }} />}
      <div className="d-flex gap-2">
        <button type="submit" className="btn btn-primary btn-sm" disabled={update.isPending}>
          {t('common.save')}
        </button>
        <button type="button" className="btn btn-outline-secondary btn-sm"
          disabled={update.isPending} onClick={() => setEditing(false)}>
          {t('common.cancel')}
        </button>
      </div>
    </form>
  );
}

function RuleEvidence({ targetId, ruleKey }: { targetId: string; ruleKey: string }) {
  const { t } = useTranslation();
  const evidence = useGetAdvisorRuleEvidence(targetId, ruleKey);
  if (evidence.isError) return <p className="small text-danger">{t('advisor.loadFailed.title')}</p>;
  if (!evidence.data?.length) return null;
  return <ul className="small list-unstyled">
    {evidence.data.map(row => <li key={row.database}>
      {row.database && <strong>{row.database} · </strong>}
      {row.latest_sample_at ? t('advisor.latestSample', { time: new Date(row.latest_sample_at).toLocaleString() }) : t('advisor.noSample')}
      {row.warmup_remaining_minutes > 0 && <> · {t('advisor.warmupMinutes', { minutes: row.warmup_remaining_minutes })}</>}
      {row.missing_inputs.length > 0 && <> · {t('advisor.missingInputs', { feeds: row.missing_inputs.join(', ') })}</>}
    </li>)}
  </ul>;
}
