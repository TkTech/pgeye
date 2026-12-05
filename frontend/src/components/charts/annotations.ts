import { createContext, type ReactNode } from 'react';

const priorityRank = { low: 0, normal: 1, high: 2 };
export const RANGE_LANE_HEIGHT = 9;
export type AnnotationPriority = keyof typeof priorityRank;

export interface ChartAnnotation {
  id: string;
  kind: string;
  at: number;
  end?: number | null;
  coverage?: readonly (readonly [number, number])[];
  scopes?: readonly string[];
  payload?: Record<string, unknown>;
  priority: AnnotationPriority;
  label: string;
  count: number;
  detail?: ReactNode;
  note?: string;
  timeLabel?: string;
}

export const ChartAnnotationContext = createContext<{
  enabled: boolean;
  compact: boolean;
  current: readonly ChartAnnotation[];
  previous: readonly ChartAnnotation[];
}>({ enabled: false, compact: false, current: [], previous: [] });

export interface AnnotationViewport {
  parent: HTMLElement;
  left: number;
  top: number;
  width: number;
  height: number;
  min: number;
  max: number;
}

export interface AnnotationMarker {
  x: number;
  right: number;
  events: ChartAnnotation[];
  lane?: number;
  coverage: Span[];
}

interface Span { x: number; right: number }

function union(spans: Span[]): Span[] {
  const result: Span[] = [];
  for (const span of spans.sort((a, b) => a.x - b.x)) {
    const last = result.at(-1);
    if (last && span.x <= last.right) last.right = Math.max(last.right, span.right);
    else result.push({ ...span });
  }
  return result;
}

const byPriority = (a: ChartAnnotation, b: ChartAnnotation) =>
  priorityRank[b.priority] - priorityRank[a.priority] || a.at - b.at || (b.end ?? b.at) - (a.end ?? a.at) || a.id.localeCompare(b.id);

export function positionAnnotations(events: readonly ChartAnnotation[], view: AnnotationViewport) {
  const points: AnnotationMarker[] = [];
  const ranges: AnnotationMarker[] = [];
  const shade: { x: number; right: number }[] = [];
  if (view.max <= view.min || view.width <= 0) return { points, ranges, shade };

  const pixel = (time: number) => view.width * (time - view.min) / (view.max - view.min);
  const endOf = (e: ChartAnnotation) => e.end === null ? view.max : e.end ?? e.at;
  const visible = events.filter(e => e.at <= view.max && endOf(e) >= view.min).sort(byPriority);
  const lanes: AnnotationMarker[][] = [[], []];
  const overflow: AnnotationMarker[] = [];
  const narrow: AnnotationMarker[] = [];
  for (const event of visible) {
    const x = Math.max(0, pixel(event.at));
    const right = Math.min(view.width, pixel(endOf(event)));
    const coverage = event.coverage?.map(([lo, hi]) => ({
      x: Math.max(x, pixel(lo)), right: Math.min(right, pixel(hi)),
    })).filter(s => s.right > s.x) ?? (right > x ? [{ x, right }] : []);
    shade.push(...coverage);
    const marker = { x, right, events: [event], coverage };
    if (right - x < 8) {
      narrow.push(marker);
      continue;
    }
    const lane = lanes.findIndex(row => row.every(m => m.right + 2 <= x || right + 2 <= m.x));
    if (lane >= 0) {
      lanes[lane]?.push(marker);
      ranges.push({ ...marker, lane });
    } else {
      overflow.push(marker);
    }
  }
  // Keep the rail height fixed. Only intersecting spans share an overflow marker.
  let merged: AnnotationMarker | undefined;
  for (const marker of overflow.sort((a, b) => a.x - b.x)) {
    if (merged && marker.x <= merged.right) {
      merged.right = Math.max(merged.right, marker.right);
      merged.events.push(...marker.events);
      merged.coverage.push(...marker.coverage);
    } else {
      merged = { ...marker, lane: lanes.length };
      ranges.push(merged);
    }
  }
  for (const marker of ranges) {
    marker.coverage = union(marker.coverage);
    marker.events.sort(byPriority);
  }
  for (const marker of narrow.sort((a, b) => a.x - b.x)) {
    const prev = points.at(-1);
    if (prev && marker.x - prev.x < 32) prev.events.push(...marker.events);
    else points.push(marker);
  }
  for (const marker of points) marker.events.sort(byPriority);
  return { points, ranges, shade: union(shade) };
}
