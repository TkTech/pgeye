import { Fragment, useState } from 'react';
import { createPortal } from 'react-dom';
import { useTranslation } from 'react-i18next';
import {
  autoUpdate, flip, FloatingFocusManager, FloatingPortal, offset, safePolygon, shift, useClick, useDismiss,
  useFloating, useFocus, useHover, useInteractions, useRole,
} from '@floating-ui/react';
import { fmtCompact, fmtSampleTime } from '@/lib/format';
import { RANGE_LANE_HEIGHT, type positionAnnotations, type AnnotationMarker, type AnnotationViewport, type ChartAnnotation } from './annotations';

function EventGroups({ events }: { events: ChartAnnotation[] }) {
  const { t } = useTranslation();
  const groups = new Map<string, [ChartAnnotation, ...ChartAnnotation[]]>();
  for (const event of events) {
    const group = groups.get(event.kind);
    if (group) group.push(event);
    else groups.set(event.kind, [event]);
  }
  return Array.from(groups, ([kind, group]) => {
    const [first] = group;
    const count = group.reduce((total, e) => total + e.count, 0);
    const examples = group.slice(0, 6);
    const omitted = count - examples.reduce((sum, e) => sum + e.count, 0);
    return <div className="pg-chart-annotation-item" key={kind}>
      <div className="fw-semibold">{first.label}{count > 1 && ` × ${fmtCompact(count)}`}</div>
      {examples.map(e => <Fragment key={e.id}>
        {events.length > 1 && e.end !== undefined && <div className="text-secondary">{annotationTime(e, t('timeline.open'))}</div>}
        {e.detail}
      </Fragment>)}
      {omitted > 0 && <div>{t('timeline.moreEvents', { count: omitted })}</div>}
      {first.note && <div className="text-secondary">{first.note}</div>}
    </div>;
  });
}

function annotationTime(event: ChartAnnotation, openLabel: string) {
  if (event.timeLabel) return event.timeLabel;
  const first = fmtSampleTime(new Date(event.at).toISOString());
  if (event.end === null) return first + ' – ' + openLabel;
  return event.end === undefined ? first : first + ' – ' + fmtSampleTime(new Date(event.end).toISOString());
}

function Notch({ marker, view }: { marker: AnnotationMarker; view: AnnotationViewport }) {
  const { x, right, events, lane } = marker;
  const count = events.reduce((sum, e) => sum + e.count, 0);
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const { refs: { setReference, setFloating }, floatingStyles, context } = useFloating({
    open, onOpenChange: setOpen, placement: 'bottom',
    middleware: [offset(5), flip(), shift({ padding: 8 })], whileElementsMounted: autoUpdate,
  });
  const hover = useHover(context, { delay: { open: 100 }, handleClose: safePolygon() });
  const focus = useFocus(context);
  const click = useClick(context, { ignoreMouse: true });
  const dismiss = useDismiss(context);
  const role = useRole(context, { role: 'dialog' });
  const { getReferenceProps, getFloatingProps } = useInteractions([hover, focus, click, dismiss, role]);
  const first = events[0];
  if (!first) return null;
  const ranged = lane !== undefined;
  const anchor = ranged ? first.at : Math.min(...events.map(e => e.at));
  const timestamp = new Date(anchor).toISOString();
  const timeLabel = events.length === 1 ? annotationTime(first, t('timeline.open')) : fmtSampleTime(timestamp);
  const description = count === 1 ? first.label : t('timeline.events', { count });
  return <div className={ranged ? 'pg-chart-range' : 'pg-chart-marker'}
    data-priority={first.priority}
    data-start={ranged && Math.min(...events.map(e => e.at)) >= view.min || undefined}
    data-open={ranged && events.some(e => e.end === null) || undefined}
    data-end={ranged && events.every(e => e.end !== null) && Math.max(...events.map(e => e.end ?? e.at)) <= view.max || undefined}
    style={{ left: x, ...(ranged && { width: right - x }) }}>
    <button type="button" ref={setReference} className={ranged ? 'pg-chart-range-hit' : 'pg-chart-notch'}
      style={ranged ? { top: `calc(100% + ${lane * RANGE_LANE_HEIGHT}px)`, height: RANGE_LANE_HEIGHT } : undefined}
      aria-label={description + ' · ' + timeLabel} {...getReferenceProps()}>
      {ranged ? <span className="pg-chart-range-bar" aria-hidden="true">
        {marker.coverage.map(span => <i key={span.x} style={{
          left: `${100 * (span.x - x) / (right - x)}%`,
          width: `${100 * (span.right - span.x) / (right - x)}%`,
        }} />)}
      </span> :
        <span className="pg-chart-notch-count" aria-hidden="true"><span>{fmtCompact(count)}</span></span>}
    </button>
    {open && <FloatingPortal>
      <FloatingFocusManager context={context} modal={false} initialFocus={-1}>
        <div ref={setFloating} style={floatingStyles} className="pg-chart-annotation-tip"
          aria-label={description + ' · ' + timeLabel} {...getFloatingProps()}>
          <time dateTime={timestamp}>{timeLabel}</time>
          <EventGroups events={events} />
        </div>
      </FloatingFocusManager>
    </FloatingPortal>}
  </div>;
}

export function ChartNotches({ layout, viewport }: {
  layout: ReturnType<typeof positionAnnotations>; viewport: AnnotationViewport;
}) {
  const { points, ranges, shade } = layout;
  if (!points.length && !ranges.length) return null;
  return createPortal(
    <div className="pg-chart-notches" style={{ top: viewport.top, left: viewport.left, width: viewport.width, height: viewport.height }}>
      {shade.map(span => <div key={span.x} className="pg-chart-range-shade"
        style={{ left: span.x, width: span.right - span.x }} />)}
      {[...ranges, ...points].map(marker => <Notch key={marker.events.map(e => e.id).join('|')} marker={marker} view={viewport} />)}
    </div>, viewport.parent,
  );
}
