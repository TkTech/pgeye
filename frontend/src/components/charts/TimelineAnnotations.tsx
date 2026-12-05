import { useTranslation } from 'react-i18next';
import { useContext, type ReactNode } from 'react';
import { useParams } from 'react-router-dom';
import { useTimeWindows } from '@/contexts/TimeRangeContext';
import { useListAnnotations } from '@/lib/generated/collection/collection';
import type { AnnotationOut } from '@/lib/generated/models';
import { pollEvery, type MetricTier, type WindowParams } from '@/lib/timeSelection';
import { REFETCH } from '@/lib/refetchIntervals';
import { ChartAnnotationContext, type ChartAnnotation, type AnnotationPriority } from './annotations';

export interface AnnotationFeedProps {
  tier: MetricTier;
  kinds?: readonly string[];
  scopes?: readonly string[];
  compact?: boolean;
  children: ReactNode;
}

export interface AnnotationSubject {
  item: AnnotationOut;
  targetId: string;
  range: WindowParams;
}

export type AnnotationPresentation = Pick<ChartAnnotation, 'label' | 'detail' | 'note' | 'timeLabel'>;

export function TimelineAnnotations({ tier, kinds, scopes, compact = false, present, children }: AnnotationFeedProps & {
  present?: (subject: AnnotationSubject) => AnnotationPresentation | undefined;
}) {
  const { t } = useTranslation();
  const { targetId = '' } = useParams();
  const { params, compareParams, compareUntil } = useTimeWindows(tier);
  const filters = { compact, ...(kinds && { kinds: kinds.join(',') }), ...(scopes && { scopes: scopes.join(',') }) };
  const current = useListAnnotations(targetId, { ...params, ...filters }, {
    query: { staleTime: REFETCH.SLOW, refetchInterval: pollEvery(params, REFETCH.SLOW) },
  });
  const previous = useListAnnotations(targetId, { ...compareParams, ...filters }, {
    query: { enabled: Boolean(compareUntil), staleTime: REFETCH.SLOW },
  });

  function annotations(data: AnnotationOut[] | undefined, range: WindowParams): ChartAnnotation[] {
    return (data ?? []).map(item => {
      const presentation = present?.({ item, targetId, range }) ?? {
        label: typeof item.payload.label === 'string' ? item.payload.label : item.kind,
        detail: typeof item.payload.description === 'string' ? item.payload.description : undefined,
      };
      return {
        id: item.id, at: Date.parse(item.at), kind: item.kind, priority: item.priority, scopes: item.scopes,
        payload: item.payload, count: item.count,
        ...(item.coverage && { coverage: item.coverage.map(([lo, hi]) => [Date.parse(lo), Date.parse(hi)] as const) }),
        ...(item.end !== item.at && { end: item.end === null ? null : Date.parse(item.end) }),
        ...presentation,
        ...(item.count > 1 && { detail: t('timeline.moreEvents', { count: item.count }) }),
      };
    });
  }
  return <ChartAnnotationContext.Provider value={{
    enabled: true, compact, current: annotations(current.data, params), previous: annotations(previous.data, compareParams),
  }}>{children}</ChartAnnotationContext.Provider>;
}

interface AnnotationFilterProps {
  children: ReactNode;
  kinds?: readonly string[];
  priorities?: readonly AnnotationPriority[];
}

export function FilterAnnotations({ kinds, priorities, children }: AnnotationFilterProps) {
  return <FilteredFeed include={item => (!kinds || kinds.includes(item.kind)) &&
    (!priorities || priorities.includes(item.priority))}>{children}</FilteredFeed>;
}

type PredicateProps = { include: (item: ChartAnnotation) => boolean; children: ReactNode };

export function FilterExactAnnotations(props: PredicateProps) {
  const { compact } = useContext(ChartAnnotationContext);
  if (compact) throw new Error('FilterExactAnnotations requires an exact feed. Apply scope filters on the page before compaction.');
  return <FilteredFeed {...props} />;
}

function FilteredFeed({ include, children }: PredicateProps) {
  const { compact, current, previous } = useContext(ChartAnnotationContext);
  return <ChartAnnotationContext.Provider value={{
    enabled: true, compact, current: current.filter(include), previous: previous.filter(include),
  }}>{children}</ChartAnnotationContext.Provider>;
}
