interface QueryStateLike {
  state: { status: string; error: unknown };
  isActive(): boolean;
}

export function httpStatus(error: unknown): number | undefined {
  if (error && typeof error === 'object' && 'status' in error && typeof error.status === 'number') {
    return error.status;
  }
}

export function anyQueryErrored(queries: readonly QueryStateLike[]): boolean {
  return queries.some((query) => {
    if (!query.isActive() || query.state.status !== 'error') return false;
    const status = httpStatus(query.state.error);
    return status === undefined || status === 408 || status === 429 || status >= 500;
  });
}
