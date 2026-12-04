const SERIES_COUNT = 8;
const FALLBACK = '#2563eb';

export function chartColorVar(index: number): string {
  return `--pg-chart-c${(index % SERIES_COUNT) + 1}`;
}

export function chartColor(index: number): string {
  if (typeof window === 'undefined' || index < 0) return FALLBACK;
  return getComputedStyle(document.documentElement)
    .getPropertyValue(chartColorVar(index))
    .trim() || FALLBACK;
}
