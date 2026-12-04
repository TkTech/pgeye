import { ApiError } from './fetcher';

export function errText(err: unknown, fallback: string): string {
  return err instanceof ApiError ? err.detail || err.message || fallback : fallback;
}
