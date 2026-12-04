export function trend<T>(
  points: readonly T[] | undefined,
  pick: (point: T) => number | null | undefined,
): number[] {
  const out: number[] = [];
  for (const point of points ?? []) {
    const value = pick(point);
    if (value != null) out.push(value);
  }
  return out;
}
