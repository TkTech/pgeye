import type { TFunction } from 'i18next';
import { Link } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { TimelineAnnotations, type AnnotationFeedProps, type AnnotationPresentation, type AnnotationSubject } from '@/components/charts/TimelineAnnotations';
import { fmtSampleTime } from '@/lib/format';
import { RelationSubject, VacuumSubject } from './RelationSubject';
import { SettingsChanges, type SettingChange } from './SettingsChanges';
import { annotationSearch } from './links';

function QuerySubject({ item, targetId, range }: AnnotationSubject) {
  const { database, object_name } = item.payload;
  const { t } = useTranslation();
  if (typeof object_name !== 'string' || !object_name) return <div>{t('timeline.server')}</div>;
  const search = new URLSearchParams(annotationSearch(range));
  if (typeof database === 'string') search.set('db', database);
  return <div><Link to={`/t/${targetId}/queries/${encodeURIComponent(object_name)}?${search}`}>{object_name}</Link>
    {typeof database === 'string' && <span className="text-secondary"> · {database}</span>}</div>;
}

type Presenter = (props: AnnotationSubject, t: TFunction) => AnnotationPresentation;

const presenters = new Map<string, Presenter>([
  ['settings_changed', ({ item, targetId, range }, t) => ({
    label: t('timeline.settingsChanged'),
    detail: Array.isArray(item.payload.changes)
      ? <SettingsChanges changes={item.payload.changes as SettingChange[]} href={`/t/${targetId}/configuration?${annotationSearch(range)}`} />
      : undefined,
  })],
  ['index_added', (props, t) => ({ label: t('timeline.indexAdded'), detail: <RelationSubject {...props} index /> })],
  ['index_removed', (props, t) => ({ label: t('timeline.indexRemoved'), detail: <RelationSubject {...props} index beforeRemoval /> })],
  ['analyze', (props, t) => ({ label: t('timeline.analyze'), detail: <RelationSubject {...props} /> })],
  ['autoanalyze', (props, t) => ({ label: t('timeline.autoanalyze'), detail: <RelationSubject {...props} /> })],
  ['vacuum', (props, t) => ({
    label: t('timeline.vacuum'),
    ...(props.item.count === 1 && { timeLabel: fmtSampleTime(props.item.at) }),
    detail: <VacuumSubject {...props} />,
  })],
  ['stats_reset', (_, t) => ({ label: t('timeline.reset'), detail: t('timeline.server'), note: t('timeline.partial') })],
  ['query_gap', (props, t) => ({ label: t('timeline.gap'), detail: <QuerySubject {...props} />, note: t('timeline.partial') })],
]);

export function PageAnnotations(props: AnnotationFeedProps) {
  const { t } = useTranslation();
  function present(subject: AnnotationSubject) {
    const { item } = subject;
    const presentation = presenters.get(item.kind)?.(subject, t);
    const after = item.payload.observed_after;
    if (presentation && typeof item.payload.reported_at === 'string' && typeof after === 'string') {
      return { ...presentation, detail: <>{presentation.detail}<div>{t('timeline.observedBetween', {
        from: fmtSampleTime(after), to: fmtSampleTime(item.at),
      })}</div></> };
    }
    return presentation;
  }
  return <TimelineAnnotations {...props} present={present} />;
}
