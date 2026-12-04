import type { InfiniteData } from '@tanstack/react-query';

export const REFETCH = {
  LIVE: 10_000,
  FAST: 15_000,
  MEDIUM: 30_000,
  SLOW: 60_000,
  CONFIG: 5 * 60_000,
} as const;

export function pollFirstPage(interval: number | false) {
  return (query: { state: { data: InfiniteData<unknown> | undefined } }) =>
    (query.state.data?.pages.length ?? 0) <= 1 ? interval : false;
}
