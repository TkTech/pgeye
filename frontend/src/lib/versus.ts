export interface Versus {
  now: number | null | undefined;
  was: number | null | undefined;
  wasLabel?: string | undefined;
}

export function versus(
  now: number | null | undefined,
  was: number | null | undefined,
  format?: (value: number) => string,
): Versus | undefined {
  if (was == null) return undefined;
  return { now, was, wasLabel: format?.(was) };
}
