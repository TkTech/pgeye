import type { ReactNode } from 'react';

import { AlertTriangle } from 'lucide-react';

import { httpStatus } from '@/lib/fetchStatus';

import { PageHeader } from './PageHeader';
import { EmptyState } from './EmptyState';
import { Spinner } from './Spinner';

interface Props<T> {
  query: { isLoading: boolean; isError?: boolean; error?: unknown; data: T | undefined };
  fallbackTitle?: ReactNode;
  notFoundLabel: string;
  loadFailedLabel: string;
  notFoundBefore?: ReactNode;
  children: (data: T) => ReactNode;
}

export function ResourceDetail<T>({
  query,
  fallbackTitle,
  notFoundLabel,
  loadFailedLabel,
  notFoundBefore,
  children,
}: Props<T>) {
  if (query.isLoading) {
    return (
      <>
        {fallbackTitle != null && <PageHeader title="-" />}
        <div className="d-flex align-items-center justify-content-center py-5">
          <Spinner size="lg" />
        </div>
      </>
    );
  }
  if (query.isError && httpStatus(query.error) !== 404) {
    return (
      <>
        {fallbackTitle != null && <PageHeader title={fallbackTitle} />}
        {notFoundBefore}
        <EmptyState
          icon={<AlertTriangle size={32} strokeWidth={1.5} />}
          title={loadFailedLabel}
        />
      </>
    );
  }
  if (query.isError || !query.data) {
    return (
      <>
        {fallbackTitle != null && <PageHeader title={fallbackTitle} />}
        {notFoundBefore}
        <EmptyState title={notFoundLabel} />
      </>
    );
  }
  return <>{children(query.data)}</>;
}
