
export const MINUTE = 60_000;
export const HOUR = 60 * MINUTE;
export const DAY = 24 * HOUR;

export const RETENTION_MINUTES = 35 * 24 * 60;

export interface Span {
  from: number;
  to: number;
}

export type RangeSelection =
  | { kind: 'relative'; minutes: number }
  | ({ kind: 'absolute' } & Span);

export type CompareSelection =
  | { kind: 'previous' }
  | { kind: 'offset'; minutes: number }
  | { kind: 'custom'; from: number };

export interface TimeSelection {
  range: RangeSelection;
  compare: CompareSelection | null;
}

export type MetricTier = 'activity' | 'metrics' | 'full';

const TIER_MIN_MINUTES: Record<MetricTier, number> = { activity: 5, metrics: 15, full: 60 };

export interface WindowParams {
  minutes: number;
  until?: string;
}

export function windowParams(range: RangeSelection, tier: MetricTier): WindowParams {
  const floor = TIER_MIN_MINUTES[tier];
  if (range.kind === 'relative') return { minutes: Math.max(range.minutes, floor) };
  return { minutes: Math.max(spanMinutes(range), floor), until: new Date(range.to).toISOString() };
}

export function pollEvery(params: { until?: string }, intervalMs: number): number | false {
  return params.until ? false : intervalMs;
}

export const QUICK_MINUTES = [15, 60, 3 * 60, 6 * 60, 12 * 60, 24 * 60, 2 * 1440, 7 * 1440, 14 * 1440, 30 * 1440];

export const DAY_BEFORE: CompareSelection = { kind: 'offset', minutes: 1440 };
export const WEEK_BEFORE: CompareSelection = { kind: 'offset', minutes: 7 * 1440 };

export const floorToMinute = (ms: number) => ms - (ms % MINUTE);
export const startOfUtcDay = (ms: number) => ms - (ms % DAY);
export function startOfUtcMonth(ms: number): number {
  const d = new Date(ms);
  return Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), 1);
}

export function addUtcMonths(month: number, delta: number): number {
  const d = new Date(month);
  return Date.UTC(d.getUTCFullYear(), d.getUTCMonth() + delta, 1);
}

export const spanMinutes = (span: Span) => Math.round((span.to - span.from) / MINUTE);

export function earliestInstant(now: number, historyMinutes: number | null): number {
  return now - Math.min(historyMinutes ?? RETENTION_MINUTES, RETENTION_MINUTES) * MINUTE;
}

export function resolveRange(range: RangeSelection, now: number): Span {
  if (range.kind === 'absolute') return { from: range.from, to: range.to };
  return { from: now - range.minutes * MINUTE, to: now };
}

export function resolveCompare(compare: CompareSelection, span: Span): Span {
  const length = span.to - span.from;
  if (compare.kind === 'custom') return { from: compare.from, to: compare.from + length };
  const shift = compare.kind === 'previous' ? length : compare.minutes * MINUTE;
  return { from: span.from - shift, to: span.to - shift };
}

export type RangeProblem = 'order' | 'future' | 'history';

export function rangeProblem(span: Span, now: number, earliest: number): RangeProblem | null {
  if (span.to - span.from < MINUTE) return 'order';
  if (span.to > now) return 'future';
  if (span.from < earliest) return 'history';
  return null;
}

export type CompareProblem = 'overlap' | 'history';

export function compareProblem(compare: CompareSelection, span: Span, earliest: number): CompareProblem | null {
  const other = resolveCompare(compare, span);
  if (other.to > span.from) return 'overlap';
  if (other.from < earliest) return 'history';
  return null;
}

export function fitCompare(compare: CompareSelection | null, span: Span, earliest: number): CompareSelection | null {
  if (compare === null || compareProblem(compare, span, earliest) === null) return compare;
  const previous: CompareSelection = { kind: 'previous' };
  return compareProblem(previous, span, earliest) === null ? previous : null;
}

export function stepSpan(span: Span, direction: -1 | 1, now: number, earliest: number): Span | null {
  const length = span.to - span.from;
  const next = { from: span.from + direction * length, to: span.to + direction * length };
  return rangeProblem(next, now, earliest) === null ? next : null;
}

const pad = (n: number) => String(n).padStart(2, '0');

export function toInputParts(ms: number): { date: string; time: string } {
  const d = new Date(ms);
  return {
    date: `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())}`,
    time: `${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}`,
  };
}

export function fromInputParts(date: string, time: string): number | null {
  const ms = Date.parse(`${date}T${time}:00Z`);
  return Number.isNaN(ms) ? null : ms;
}

const URL_KEYS = ['last', 'from', 'to', 'cmp'] as const;
const LEGACY_URL_KEYS = ['window', 'granularity'];

const toUrlInstant = (ms: number) => `${new Date(ms).toISOString().slice(0, 16)}Z`;

function parseMinutes(raw: string | null): number | null {
  const n = Number(raw);
  return raw && Number.isInteger(n) && n > 0 && n <= RETENTION_MINUTES ? n : null;
}

function parseInstant(raw: string | null): number | null {
  const ms = raw ? Date.parse(raw) : NaN;
  return Number.isNaN(ms) ? null : floorToMinute(ms);
}

export function selectionUrlKey(search: URLSearchParams): string {
  const selection = new URLSearchParams();
  for (const key of URL_KEYS) {
    const value = search.get(key);
    if (value !== null) selection.set(key, value);
  }
  return selection.toString();
}

export function decodeSelection(search: URLSearchParams): TimeSelection | null {
  const from = parseInstant(search.get('from'));
  const to = parseInstant(search.get('to'));
  const last = parseMinutes(search.get('last'));
  let range: RangeSelection;
  if (from !== null && to !== null && to - from >= MINUTE) range = { kind: 'absolute', from, to };
  else if (last !== null) range = { kind: 'relative', minutes: last };
  else return null;

  const given = search.get('cmp');
  let compare: CompareSelection | null = null;
  if (given === 'prev') compare = { kind: 'previous' };
  else if (parseMinutes(given) !== null) compare = { kind: 'offset', minutes: Number(given) };
  else if (parseInstant(given) !== null) compare = { kind: 'custom', from: parseInstant(given)! };
  return { range, compare };
}

export function encodeSelection(selection: TimeSelection, search: URLSearchParams): URLSearchParams {
  const next = new URLSearchParams(search);
  for (const key of [...URL_KEYS, ...LEGACY_URL_KEYS]) next.delete(key);
  const { range, compare } = selection;
  if (range.kind === 'relative') next.set('last', String(range.minutes));
  else {
    next.set('from', toUrlInstant(range.from));
    next.set('to', toUrlInstant(range.to));
  }
  if (compare?.kind === 'previous') next.set('cmp', 'prev');
  else if (compare?.kind === 'offset') next.set('cmp', String(compare.minutes));
  else if (compare?.kind === 'custom') next.set('cmp', toUrlInstant(compare.from));
  return next;
}

export function selectionKey(selection: TimeSelection): string {
  return encodeSelection(selection, new URLSearchParams()).toString();
}

export function fitSelection(selection: TimeSelection, now: number, earliest: number): TimeSelection {
  const limit = Math.round((now - earliest) / MINUTE);
  let { range } = selection;
  const span = resolveRange(range, now);
  if (range.kind === 'relative' ? range.minutes > limit : rangeProblem(span, now, earliest) !== null) {
    range = { kind: 'relative', minutes: Math.max(1, Math.min(spanMinutes(span), limit)) };
  }
  const compare = fitCompare(selection.compare, resolveRange(range, now), earliest);
  return range === selection.range && compare === selection.compare ? selection : { range, compare };
}

export function compareWindow(selection: TimeSelection, now: number, tier: MetricTier): WindowParams | null {
  if (selection.compare === null) return null;
  const other = resolveCompare(selection.compare, resolveRange(selection.range, now));
  return { minutes: windowParams(selection.range, tier).minutes, until: new Date(other.to).toISOString() };
}
