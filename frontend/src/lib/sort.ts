import { useMemo } from 'react';

import type { SortState } from '@/components/common/DataTable';

export type SortDir = 'asc' | 'desc';

export function cmp(a: unknown, b: unknown, dir: SortDir): number {
  if (a == null && b == null) return 0;
  if (a == null) return 1;
  if (b == null) return -1;
  const factor = dir === 'asc' ? 1 : -1;
  if (typeof a === 'number' && typeof b === 'number') return (a - b) * factor;
  return String(a).localeCompare(String(b), undefined, { numeric: true }) * factor;
}

export function cmpAge(
  a: string | null | undefined,
  b: string | null | undefined,
  dir: SortDir,
): number {
  if (!a && !b) return 0;
  if (!a) return 1;
  if (!b) return -1;
  const factor = dir === 'desc' ? -1 : 1;
  return (new Date(a).getTime() - new Date(b).getTime()) * factor;
}

export function useSorted<Row>(
  rows: Row[],
  sort: SortState | undefined,
  accessors: Record<string, (row: Row) => unknown>,
): Row[] {
  return useMemo(() => {
    if (!sort) return rows;
    const pick = accessors[sort.id];
    if (!pick) return rows;
    return [...rows].sort((a, b) => cmp(pick(a), pick(b), sort.dir));
  }, [rows, sort, accessors]);
}
