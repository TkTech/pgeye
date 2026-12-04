import type { ErrorEvent } from '@sentry/react';
import { matchRoutes, type RouteObject } from 'react-router-dom';

export function scrubSentryEvent(event: ErrorEvent, routes: RouteObject[]): ErrorEvent {
  function routePattern(url: unknown): string {
    if (typeof url !== 'string') return 'unmatched';
    try {
      const { pathname } = new URL(url, 'https://localhost');
      return matchRoutes(routes, pathname, '/app')?.at(-1)?.route.path ?? 'unmatched';
    } catch {
      return 'unmatched';
    }
  }

  if (event.request) {
    event.request = { url: routePattern(event.request.url), ...(event.request.method !== undefined && { method: event.request.method }) };
  }
  if (!event.breadcrumbs) return event;
  event.breadcrumbs = event.breadcrumbs.map((crumb) => {
    if (crumb.category === 'navigation') {
      return { ...crumb, data: { from: routePattern(crumb.data?.from), to: routePattern(crumb.data?.to) } };
    }
    if (crumb.category === 'fetch' || crumb.category === 'xhr') {
      const method: unknown = crumb.data?.method;
      const status: unknown = crumb.data?.status_code;
      return {
        ...crumb,
        data: {
          ...(typeof method === 'string' && { method }),
          ...(typeof status === 'number' && { status_code: status }),
        },
      };
    }
    return crumb;
  });
  return event;
}
