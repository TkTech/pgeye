import { createContext, useCallback, useContext, useEffect, useMemo } from 'react';
import { keepPreviousData } from '@tanstack/react-query';
import { fmtWindow } from '@/lib/format';
import {
  compareWindow, earliestInstant, fitCompare, floorToMinute, MINUTE, resolveCompare, resolveRange, windowParams,
  type MetricTier, type Span, type TimeSelection, type WindowParams,
} from '@/lib/timeSelection';

const NO_WINDOW: WindowParams = { minutes: 0 };

interface Ctx {
  selection: TimeSelection;
  choose: (next: TimeSelection, history?: 'push' | 'replace') => void;
  historyMinutes: number | null;
  now: number;
  scope: MetricTier | null;
  setScope: (scope: MetricTier | null) => void;
}

export const TimeRangeContext = createContext<Ctx | null>(null);

function useTimeRangeContext(): Ctx {
  const ctx = useContext(TimeRangeContext);
  if (!ctx) throw new Error('useTimeRange needs a TimeRangeProvider');
  return ctx;
}

export function useTimeRangeControl() {
  const { selection, choose, historyMinutes, scope } = useTimeRangeContext();
  return { selection, choose, historyMinutes, visible: scope !== null };
}

export function useTimeRange(tier: MetricTier) {
  const { setScope } = useTimeRangeContext();

  useEffect(() => {
    setScope(tier);
    return () => setScope(null);
  }, [tier, setScope]);

  return useTimeWindows(tier);
}

export function useTimeWindows(tier: MetricTier) {
  const { selection, now } = useTimeRangeContext();
  const params = useMemo(() => windowParams(selection.range, tier), [selection.range, tier]);
  const compare = useMemo(() => compareWindow(selection, now, tier), [selection, now, tier]);
  const comparing = compare !== null;
  const compareQuery = useMemo(
    () => (comparing ? { enabled: true, placeholderData: keepPreviousData } : { enabled: false }),
    [comparing],
  );
  return {
    params,
    window: fmtWindow(params.minutes),
    compareParams: compare ?? NO_WINDOW,
    compareUntil: compare?.until,
    compareQuery,
  };
}

export function useAsOf(): { until?: string } {
  const range = useContext(TimeRangeContext)?.selection.range;
  const until = range?.kind === 'absolute' ? new Date(range.to).toISOString() : undefined;
  return useMemo(() => (until ? { until } : {}), [until]);
}

export function useCompareSpans(): { current: Span; previous: Span } | null {
  const ctx = useContext(TimeRangeContext);
  return useMemo(() => {
    if (!ctx || ctx.selection.compare === null) return null;
    const current = resolveRange(ctx.selection.range, ctx.now);
    return { current, previous: resolveCompare(ctx.selection.compare, current) };
  }, [ctx]);
}

export function useTimeRangeZoom() {
  const ctx = useContext(TimeRangeContext);
  const compare = ctx?.selection.compare ?? null;
  const choose = ctx?.choose;
  const historyMinutes = ctx?.historyMinutes ?? null;
  const zoom = useCallback(
    (fromMs: number, toMs: number) => {
      const now = floorToMinute(Date.now());
      const from = floorToMinute(fromMs);
      const to = Math.min(Math.max(floorToMinute(toMs + MINUTE - 1), from + MINUTE), now);
      if (to - from < MINUTE) return;
      const span = { from, to };
      choose?.(
        { range: { kind: 'absolute', ...span }, compare: fitCompare(compare, span, earliestInstant(now, historyMinutes)) },
        'push',
      );
    },
    [compare, choose, historyMinutes],
  );
  return ctx?.scope ? zoom : null;
}
