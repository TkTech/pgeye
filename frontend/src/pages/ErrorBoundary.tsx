import { useEffect } from 'react';
import { Link, isRouteErrorResponse, useRouteError } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import * as Sentry from '@sentry/react';

import { ApiError } from '@/lib/fetcher';

export default function ErrorBoundaryPage() {
  const { t } = useTranslation();
  const error = useRouteError();

  useEffect(() => {
    if (error && !isRouteErrorResponse(error) && !(error instanceof ApiError)) {
      Sentry.captureException(error);
    }
  }, [error]);

  const title = t('errorBoundary.title');
  let status: number | null = null;
  let detail: string | null = null;

  if (isRouteErrorResponse(error)) {
    status = error.status;
    detail = error.statusText || null;
  } else if (error instanceof ApiError) {
    status = error.status;
    detail = error.detail || error.message || null;
  } else if (error instanceof Error) {
    detail = error.message;
  }

  const isDev = import.meta.env.DEV;
  const stack = error instanceof Error ? error.stack : null;

  return (
    <div
      className="d-flex align-items-center justify-content-center text-center"
      style={{ minHeight: '60vh' }}
    >
      <div className="pg-message-panel">
        <div className="display-1 fw-bold text-secondary mb-2">
          {status ?? '!'}
        </div>
        <h1 className="h4 mb-2">{title}</h1>
        {detail ? (
          <p className="small text-secondary mb-4">
            <code>{detail}</code>
          </p>
        ) : null}
        <div className="d-flex gap-2 justify-content-center">
          <button
            type="button"
            className="btn btn-outline-secondary"
            onClick={() => window.location.reload()}
          >
            {t('errorBoundary.reload')}
          </button>
          <Link to="/" className="btn btn-primary">
            {t('errorBoundary.backHome')}
          </Link>
        </div>
        {isDev && stack ? (
          <details className="mt-4 text-start">
            {/* i18next-instrument-ignore-next-line */}
            <summary className="small text-secondary">Stack (dev)</summary>
            <pre
              className="small mt-2 p-2 text-start"
              style={{ whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}
            >
              <code>{stack}</code>
            </pre>
          </details>
        ) : null}
      </div>
    </div>
  );
}
