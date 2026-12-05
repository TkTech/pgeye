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

export function TimelineAnnotations({ tier, kinds, scopes, compact = false, present, children }: AnnotationFeedProps & {
  present: (item: AnnotationOut, targetId: string, range: WindowParams) => Pick<ChartAnnotation, 'label' | 'detail' | 'note' | 'timeLabel'>;
}) {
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
    return (data ?? []).map(item => ({
      id: item.id, at: Date.parse(item.at), kind: item.kind, priority: item.priority, scopes: item.scopes,
      payload: item.payload, count: item.count,
      ...(item.coverage && { coverage: item.coverage.map(([lo, hi]) => [Date.parse(lo), Date.parse(hi)] as const) }),
      ...(item.end !== item.at && { end: item.end === null ? null : Date.parse(item.end) }),
      ...present(item, targetId, range),
    }));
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
