import { useEffect } from 'react';
import { matchRoutes, useLocation, type RouteObject } from 'react-router-dom';

declare global {
  interface Window {
    umami?: {
      track: (payload: (props: Record<string, unknown>) => Record<string, unknown>) => void;
    };
  }
}

export function useAnalytics(routes: RouteObject[]): void {
  const { pathname } = useLocation();

  useEffect(() => {
    if (!window.umami) return;
    const matches = matchRoutes(routes, pathname);
    const pattern = matches?.[matches.length - 1]?.route.path ?? 'unmatched';
    window.umami.track((props) => ({ ...props, url: pattern, referrer: '', title: '' }));
  }, [pathname, routes]);
}
