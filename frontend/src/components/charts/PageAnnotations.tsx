import { Link } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import type { AnnotationOut } from '@/lib/generated/models';
import { fmtSampleTime } from '@/lib/format';
import { MINUTE, selectionKey, type WindowParams } from '@/lib/timeSelection';
import { TimelineAnnotations, type AnnotationFeedProps } from './TimelineAnnotations';
import { useEventLabels } from './useEventLabels';

interface SettingChange {
  name: string;
  value?: [string | null, string | null];
  reset?: [string, string];
  pending_restart?: boolean;
}

function SettingsChanges({ changes }: { changes: SettingChange[] }) {
  const { t } = useTranslation();
  const value = (v: string) => <code>{v || '""'}</code>;
  function difference([before, after]: [string | null, string | null]) {
    if (before === null) return <>{t('timeline.settingAdded')} {value(after ?? '')}</>;
    if (after === null) return <>{t('timeline.settingRemoved')} {value(before)}</>;
    return <>{value(before)} → {value(after)}</>;
  }
  return <ul className="list-unstyled mb-1">{changes.map(change => <li key={change.name} className="mt-1">
    <strong>{change.name}</strong>
    {change.value && <div>{difference(change.value)}</div>}
    {change.reset && <div>{t('timeline.resetValue')} · {difference(change.reset)}</div>}
    {change.pending_restart !== undefined && <div>{change.pending_restart
      ? t('timeline.restartPending') : t('timeline.restartCleared')}</div>}
  </li>)}</ul>;
}

function EventSubject({ targetId, item, kind, range }: {
  targetId: string; item: AnnotationOut; kind: string; range: WindowParams;
}) {
  const { t } = useTranslation();
  const field = (name: string) => typeof item.payload[name] === 'string' ? item.payload[name] : '';
  const database = field('database');
  const schema_name = field('schema_name');
  const relation = field('relation');
  const object_name = field('object_name');
  const observed_after = field('observed_after');

  const base = `/t/${targetId}`;
  const end = kind === 'index_removed' && observed_after
    ? Math.ceil(Date.parse(observed_after) / MINUTE) * MINUTE
    : range.until ? Date.parse(range.until) : undefined;
  const search = selectionKey({
    range: end === undefined ? { kind: 'relative', minutes: range.minutes }
      : { kind: 'absolute', from: end - range.minutes * MINUTE, to: end },
    compare: null,
  });

  if (kind === 'settings_changed' && Array.isArray(item.payload.changes)) {
    return <><SettingsChanges changes={item.payload.changes as SettingChange[]} />
      <Link to={`${base}/configuration?${search}`}>{t('timeline.currentConfiguration')}</Link></>;
  }
  if (kind === 'query_gap' && object_name) {
    const query = new URLSearchParams(search);
    if (database) query.set('db', database);
    return <div><Link to={`${base}/queries/${encodeURIComponent(object_name)}?${query}`}>{object_name}</Link>
      {database && <span className="text-secondary"> · {database}</span>}</div>;
  }
  if (!relation || !database || !schema_name) {
    return <div>{[database, schema_name, relation, object_name].filter(Boolean).join(' · ') || t('timeline.server')}</div>;
  }

  const tablePath = [database, schema_name, relation].map(encodeURIComponent).join('/');
  const table = <Link to={`${base}/tables/${tablePath}?${search}`}>{schema_name}.{relation}</Link>;
  const index = (kind === 'index_added' || kind === 'index_removed') && object_name;
  return <div className="pg-annotation-subject">
    {index && <Link to={`${base}/indexes/${tablePath}/${encodeURIComponent(object_name)}?${search}`}>{object_name}</Link>}
    <div>{table}<span className="text-secondary"> · {database}</span></div>
  </div>;
}

export function PageAnnotations(props: AnnotationFeedProps) {
  const { t } = useTranslation();
  const labels = useEventLabels();
  function present(item: AnnotationOut, targetId: string, range: WindowParams) {
    const known = Object.hasOwn(labels, item.kind);
    const label = (known ? labels[item.kind] : undefined) ?? (typeof item.payload.label === 'string' ? item.payload.label : item.kind);
    const link = <EventSubject targetId={targetId} item={item} kind={item.kind} range={range} />;
    const after = item.payload.observed_after;
    const subject = typeof item.payload.reported_at === 'string' && typeof after === 'string'
      ? <>{link}<div>{t('timeline.observedBetween', { from: fmtSampleTime(after), to: fmtSampleTime(item.at) })}</div></>
      : link;
    if (item.kind === 'vacuum' && item.count === 1) {
      const seen = item.last_observed_at;
      return {
        label, timeLabel: fmtSampleTime(item.at),
        detail: <>{subject}
          {seen && <div>{t('timeline.lastSeen', { time: fmtSampleTime(seen) })}</div>}
          <div>{item.observed_before_end && item.end
            ? t('timeline.confirmedFinishedBy', { time: fmtSampleTime(item.end) })
            : t('timeline.completionUnconfirmed')}</div>
        </>,
      };
    }
    const note = ['stats_reset', 'query_gap'].includes(item.kind) ? t('timeline.partial') : undefined;
    return {
      label, ...(note && { note }),
      detail: item.count > 1 ? t('timeline.moreEvents', { count: item.count }) :
        known ? subject :
        typeof item.payload.description === 'string' ? item.payload.description : undefined,
    };
  }
  return <TimelineAnnotations {...props} present={present} />;
}
