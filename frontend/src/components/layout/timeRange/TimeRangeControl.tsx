import { useState } from 'react';
import {
  FloatingFocusManager,
  FloatingOverlay,
  FloatingPortal,
  autoUpdate,
  offset,
  shift,
  useClick,
  useDismiss,
  useFloating,
  useInteractions,
  useRole,
} from '@floating-ui/react';
import { CalendarClock, ChevronLeft, ChevronRight } from 'lucide-react';
import { useTranslation } from 'react-i18next';

import { useTimeRangeControl } from '@/contexts/TimeRangeContext';
import {
  earliestInstant,
  fitCompare,
  floorToMinute,
  MINUTE,
  resolveRange,
  spanMinutes,
  stepSpan,
  type RangeSelection,
} from '@/lib/timeSelection';
import { useMediaQuery } from '@/lib/useMediaQuery';
import { TimeRangePanel } from './TimeRangePanel';
import { useRangeLabels } from './useRangeLabels';

const currentMinute = () => floorToMinute(Date.now());

export function TimeRangeControl() {
  const { t } = useTranslation();
  const labels = useRangeLabels();
  const { selection, choose, historyMinutes, visible } = useTimeRangeControl();
  const [now, setNow] = useState(() => currentMinute());
  const [open, setOpen] = useState(false);
  const sheet = useMediaQuery('(max-width: 767.98px)');

  const { refs: { setFloating, setReference }, floatingStyles, context } = useFloating({
    open,
    onOpenChange: (next) => {
      if (next) setNow(currentMinute());
      setOpen(next);
    },
    placement: 'bottom-end',
    middleware: [offset(8), shift({ padding: 8 })],
    whileElementsMounted: autoUpdate,
  });
  const { getReferenceProps, getFloatingProps } = useInteractions([
    useClick(context),
    useDismiss(context),
    useRole(context, { role: 'dialog' }),
  ]);

  if (!visible) return null;

  const earliest = earliestInstant(now, historyMinutes);
  const span = resolveRange(selection.range, now);
  const live = selection.range.kind === 'relative';

  const step = (direction: -1 | 1) => {
    const current = currentMinute();
    const limit = earliestInstant(current, historyMinutes);
    const next = stepSpan(resolveRange(selection.range, current), direction, current, limit);
    setNow(current);
    if (next) choose({ range: { kind: 'absolute', ...next }, compare: fitCompare(selection.compare, next, limit) });
  };

  const goLive = () => {
    const current = currentMinute();
    const range: RangeSelection = { kind: 'relative', minutes: spanMinutes(span) };
    setNow(current);
    choose({
      range,
      compare: fitCompare(selection.compare, resolveRange(range, current), earliestInstant(current, historyMinutes)),
    });
  };

  const panel = (
    <FloatingFocusManager context={context} modal>
      <div
        ref={setFloating}
        style={sheet ? undefined : floatingStyles}
        className={`pg-range-popover${sheet ? ' is-sheet' : ''}`}
        aria-label={t('timeRange.title')}
        {...getFloatingProps()}
      >
        <TimeRangePanel
          selection={selection}
          now={now}
          earliest={earliest}
          historyMinutes={Math.round((now - earliest) / MINUTE)}
          onApply={(next) => {
            choose(next);
            setOpen(false);
          }}
          onCancel={() => setOpen(false)}
        />
      </div>
    </FloatingFocusManager>
  );

  return (
    <div className="pg-range-control">
      <div className="btn-group btn-group-sm">
        <button
          type="button"
          className="btn btn-outline-secondary"
          aria-label={t('timeRange.earlier')}
          title={t('timeRange.earlier')}
          disabled={stepSpan(span, -1, now, earliest) === null}
          onClick={() => step(-1)}
        >
          <ChevronLeft size={16} />
        </button>
        <button
          type="button"
          ref={setReference}
          className="btn btn-outline-secondary pg-range-trigger"
          aria-haspopup="dialog"
          {...getReferenceProps()}
        >
          <CalendarClock size={15} aria-hidden="true" />
          <span className="pg-range-trigger-text">
            <span className="pg-range-trigger-range">{labels.range(selection.range, span)}</span>
            {selection.compare ? (
              <span className="pg-range-trigger-compare">{labels.compare(selection.compare, span)}</span>
            ) : null}
          </span>
          {/* i18next-instrument-ignore */}
          <span className="pg-range-trigger-zone" title={t('table.utcNote')}>UTC</span>
        </button>
        <button
          type="button"
          className="btn btn-outline-secondary"
          aria-label={t('timeRange.later')}
          title={t('timeRange.later')}
          disabled={live || stepSpan(span, 1, now, earliest) === null}
          onClick={() => step(1)}
        >
          <ChevronRight size={16} />
        </button>
      </div>
      {live ? null : (
        <button
          type="button"
          className="btn btn-sm btn-outline-secondary pg-range-live"
          title={t('timeRange.liveHint')}
          onClick={goLive}
        >
          {t('timeRange.live')}
        </button>
      )}
      {open ? (
        <FloatingPortal>
          {sheet ? (
            <FloatingOverlay lockScroll className="pg-range-backdrop">{panel}</FloatingOverlay>
          ) : (
            panel
          )}
        </FloatingPortal>
      ) : null}
    </div>
  );
}
