import { Link } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { fmtSampleTime } from '@/lib/format';
import type { AnnotationSubject } from '@/components/charts/TimelineAnnotations';
import { annotationSearch } from './links';

export function RelationSubject({ item, targetId, range, index, beforeRemoval }: AnnotationSubject & {
  index?: boolean; beforeRemoval?: boolean;
}) {
  const { t } = useTranslation();
  const { database, schema_name, relation, object_name, observed_after } = item.payload;
  const name = typeof object_name === 'string' ? object_name : '';
  if (typeof database !== 'string' || typeof schema_name !== 'string' || typeof relation !== 'string') {
    return <div>{[database, schema_name, relation, name].filter(Boolean).join(' · ') || t('timeline.server')}</div>;
  }
  const path = [database, schema_name, relation].map(encodeURIComponent).join('/');
  const search = annotationSearch(range, beforeRemoval && typeof observed_after === 'string' ? observed_after : undefined);
  return <div className="pg-annotation-subject">
    {index && name && <Link to={`/t/${targetId}/indexes/${path}/${encodeURIComponent(name)}?${search}`}>{name}</Link>}
    <div><Link to={`/t/${targetId}/tables/${path}?${search}`}>{schema_name}.{relation}</Link>
      <span className="text-secondary"> · {database}</span></div>
  </div>;
}

export function VacuumSubject(props: AnnotationSubject) {
  const { t } = useTranslation();
  const { last_observed_at, end, observed_before_end } = props.item;
  return <><RelationSubject {...props} />
    {last_observed_at && <div>{t('timeline.lastSeen', { time: fmtSampleTime(last_observed_at) })}</div>}
    <div>{observed_before_end && end ? t('timeline.confirmedFinishedBy', { time: fmtSampleTime(end) })
      : t('timeline.completionUnconfirmed')}</div>
  </>;
}
