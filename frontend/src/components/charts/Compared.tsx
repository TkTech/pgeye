import { useCallback, useId, useMemo, useState, type ReactNode } from 'react';

import { Spinner } from '@/components/common/Spinner';
import { useCompareSpans } from '@/contexts/TimeRangeContext';
import { fmtSpan } from '@/lib/format';
import { ComparePaneContext, type Extent } from './comparison';

interface Props<T> {
  current: T;
  previous: T | null | undefined;
  children: (input: T) => ReactNode;
}

const sameExtent = (a: Extent | null, b: Extent | null) => a?.[0] === b?.[0] && a?.[1] === b?.[1];

export function Compared<T>({ current, previous, children }: Props<T>) {
  const spans = useCompareSpans();
  const syncKey = useId();
  const [extents, setExtents] = useState<{ selected: Extent | null; compared: Extent | null }>(
    { selected: null, compared: null },
  );
  const reportCurrent = useCallback((extent: Extent | null) => {
    setExtents((prev) => (sameExtent(prev.selected, extent) ? prev : { ...prev, selected: extent }));
  }, []);
  const reportPrevious = useCallback((extent: Extent | null) => {
    setExtents((prev) => (sameExtent(prev.compared, extent) ? prev : { ...prev, compared: extent }));
  }, []);
  const shiftMs = spans ? spans.current.from - spans.previous.from : 0;
  const currentPane = useMemo(
    () => ({ syncKey, zoomShiftMs: 0, peerExtent: extents.compared, reportExtent: reportCurrent }),
    [syncKey, extents.compared, reportCurrent],
  );
  const previousPane = useMemo(
    () => ({ syncKey, zoomShiftMs: shiftMs, peerExtent: extents.selected, reportExtent: reportPrevious }),
    [syncKey, shiftMs, extents.selected, reportPrevious],
  );

  if (!spans) return <>{children(current)}</>;
  return (
    <div className="pg-compared">
      <div className="pg-compared-pane">
        <div className="pg-compared-label">{fmtSpan(spans.current.from, spans.current.to)}</div>
        <ComparePaneContext.Provider value={currentPane}>{children(current)}</ComparePaneContext.Provider>
      </div>
      <div className="pg-compared-pane is-comparison">
        <div className="pg-compared-label">{fmtSpan(spans.previous.from, spans.previous.to)}</div>
        {previous == null ? (
          <div className="pg-compared-loading"><Spinner /></div>
        ) : (
          <ComparePaneContext.Provider value={previousPane}>{children(previous)}</ComparePaneContext.Provider>
        )}
      </div>
    </div>
  );
}
