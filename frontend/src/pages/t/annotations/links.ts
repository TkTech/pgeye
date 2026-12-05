import { MINUTE, selectionKey, type WindowParams } from '@/lib/timeSelection';

export function annotationSearch(range: WindowParams, observedAt?: string): string {
  const end = observedAt
    ? Math.ceil(Date.parse(observedAt) / MINUTE) * MINUTE
    : range.until ? Date.parse(range.until) : undefined;
  return selectionKey({
    range: end === undefined ? { kind: 'relative', minutes: range.minutes }
      : { kind: 'absolute', from: end - range.minutes * MINUTE, to: end },
    compare: null,
  });
}
