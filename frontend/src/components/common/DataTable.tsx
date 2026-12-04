import { ArrowDown, ArrowUp, ArrowUpDown, Search, X } from 'lucide-react';
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import type { ReactNode } from 'react';

import { useTranslation } from 'react-i18next';

import type { Versus } from '@/lib/versus';

import { Change } from './Change';
import { Spinner } from './Spinner';

function ChangeCell({ value }: { value: Versus | undefined }) {
  return value ? <Change {...value} /> : null;
}

export interface Column<Row> {
  id: string;
  header: ReactNode;
  cell: (row: Row) => ReactNode;
  change?: (row: Row) => Versus | undefined;
  sortable?: boolean;
  numeric?: boolean;
  width?: string | number;
  hiddenByDefault?: boolean;
}

export type SortDir = 'asc' | 'desc';

const SORT_ARIA: Record<SortDir, 'ascending' | 'descending'> = {
  asc: 'ascending',
  desc: 'descending',
};

export interface SortState {
  id: string;
  dir: SortDir;
}

interface Props<Row> {
  rows: Row[];
  columns: Column<Row>[];
  rowKey: (row: Row) => string;
  sort?: SortState | undefined;
  onSortChange?: (next: SortState | undefined) => void;
  search?: string;
  onSearchChange?: (next: string) => void;
  searchPlaceholder?: string;
  toolbarExtra?: ReactNode;
  hasNextPage?: boolean;
  fetchNextPage?: () => void;
  isFetchingNextPage?: boolean;
  isLoading?: boolean | undefined;
  isError?: boolean;
  isFetching?: boolean | undefined;
  emptyState?: ReactNode;
  rowClassName?: (row: Row) => string | undefined;
  caption: string;
}

export function DataTable<Row>({
  rows,
  columns,
  rowKey,
  sort,
  onSortChange,
  search,
  onSearchChange,
  searchPlaceholder,
  toolbarExtra,
  hasNextPage,
  fetchNextPage,
  isFetchingNextPage,
  isLoading,
  isError,
  isFetching,
  emptyState,
  rowClassName,
  caption,
}: Props<Row>) {
  const { t } = useTranslation();
  const [hidden, setHidden] = useState<Record<string, boolean>>(() => {
    const h: Record<string, boolean> = {};
    columns.forEach((c) => {
      if (c.hiddenByDefault) h[c.id] = true;
    });
    return h;
  });
  const visibleColumns = useMemo(
    () => columns.filter((c) => !hidden[c.id]),
    [columns, hidden],
  );

  const sentinelRef = useRef<HTMLTableRowElement | null>(null);
  useEffect(() => {
    if (!hasNextPage || !fetchNextPage) return;
    const el = sentinelRef.current;
    if (!el) return;
    const obs = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting) && !isFetchingNextPage) {
          fetchNextPage();
        }
      },
      { root: el.closest('.pg-table-scroller'), rootMargin: '200px 0px' },
    );
    obs.observe(el);
    return () => obs.disconnect();
  }, [hasNextPage, fetchNextPage, isFetchingNextPage]);

  const onHeaderClick = useCallback(
    (col: Column<Row>) => {
      if (!col.sortable || !onSortChange) return;
      if (!sort || sort.id !== col.id) onSortChange({ id: col.id, dir: 'desc' });
      else if (sort.dir === 'desc') onSortChange({ id: col.id, dir: 'asc' });
      else onSortChange(undefined);
    },
    [sort, onSortChange],
  );

  const colCount = visibleColumns.length;
  const showInitialLoading = Boolean(isLoading) && rows.length === 0;
  const showEmpty = !isError && !showInitialLoading && rows.length === 0;
  const showRefetchSpinner =
    Boolean(isFetching) && !showInitialLoading && rows.length > 0;

  return (
    <div className="pg-table-shell">
      <div className="pg-table-toolbar">
        {onSearchChange ? (
          <div className="input-group input-group-sm" style={{ maxWidth: 320 }}>
            <span className="input-group-text bg-transparent">
              <Search size={14} />
            </span>
            <input
              className="form-control"
              type="search"
              aria-label={searchPlaceholder ?? t('table.searchPlaceholder')}
              placeholder={searchPlaceholder ?? t('table.searchPlaceholder')}
              value={search ?? ''}
              onChange={(e) => onSearchChange(e.target.value)}
            />
            {search ? (
              <button
                type="button"
                className="btn btn-outline-secondary"
                onClick={() => onSearchChange('')}
                aria-label={t('table.clearSearch')}
              >
                <X size={14} />
              </button>
            ) : null}
          </div>
        ) : null}

        <ColumnMenu
          columns={columns}
          hidden={hidden}
          onToggle={(id) => setHidden((h) => ({ ...h, [id]: !h[id] }))}
        />

        <div className="text-secondary small ms-auto d-flex align-items-center gap-2">
          {showRefetchSpinner ? <Spinner ariaLabel={t('table.refreshing')} /> : null}
          <span>
            {hasNextPage
              ? t('table.loadedMore', { count: rows.length })
              : t('table.loaded', { count: rows.length })}
          </span>
        </div>

        {toolbarExtra}
      </div>

      <div className="pg-table-scroller">
        <table className="table table-sm table-hover mb-0">
          <caption className="visually-hidden">{caption}</caption>
          <colgroup>
            {visibleColumns.map((c) => (
              <col
                key={c.id}
                style={c.width ? { width: typeof c.width === 'number' ? `${c.width}px` : c.width } : undefined}
              />
            ))}
          </colgroup>
          <thead>
            <tr>
              {visibleColumns.map((c) => {
                const active = sort?.id === c.id;
                return (
                  <th
                    key={c.id}
                    scope="col"
                    className={c.numeric ? 'pg-num' : undefined}
                    aria-sort={
                      c.sortable ? (active ? SORT_ARIA[sort.dir] : 'none') : undefined
                    }
                  >
                    {c.sortable ? (
                      <button
                        type="button"
                        className="pg-th-sort"
                        onClick={() => onHeaderClick(c)}
                      >
                        {c.header}
                        <SortIndicator active={active} dir={active ? sort.dir : undefined} />
                      </button>
                    ) : (
                      c.header
                    )}
                  </th>
                );
              })}
            </tr>
          </thead>
          <tbody>
            {isError && (
              <tr>
                <td colSpan={colCount} className="text-secondary text-center py-2">
                  <span role="alert">{t('common.unavailable')}</span>
                </td>
              </tr>
            )}
            {showInitialLoading ? (
              <tr>
                <td colSpan={colCount}>
                  <Spinner size="lg" label={t('common.loading')} />
                </td>
              </tr>
            ) : showEmpty ? (
              <tr>
                <td colSpan={colCount}>
                  {emptyState ?? (
                    <div className="pg-empty">
                      <div className="fw-medium">{t('table.noMatchingRows')}</div>
                    </div>
                  )}
                </td>
              </tr>
            ) : (
              rows.map((row) => (
                <tr key={rowKey(row)} className={rowClassName?.(row)}>
                  {visibleColumns.map((c) => (
                    <td
                      key={c.id}
                      className={c.numeric ? 'pg-num' : undefined}
                    >
                      {c.cell(row)}
                      {c.change ? <ChangeCell value={c.change(row)} /> : null}
                    </td>
                  ))}
                </tr>
              ))
            )}
            {hasNextPage ? (
              <tr ref={sentinelRef}>
                <td colSpan={colCount} className="text-secondary small text-center py-2">
                  {isFetchingNextPage ? t('table.loadingMore') : t('table.scrollToLoad')}
                </td>
              </tr>
            ) : null}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function SortIndicator({ active, dir }: { active: boolean; dir?: SortDir | undefined }) {
  if (!active) return <ArrowUpDown size={12} className="text-secondary" />;
  return dir === 'desc' ? <ArrowDown size={12} /> : <ArrowUp size={12} />;
}

interface ColumnMenuProps<Row> {
  columns: Column<Row>[];
  hidden: Record<string, boolean>;
  onToggle: (id: string) => void;
}

function ColumnMenu<Row>({ columns, hidden, onToggle }: ColumnMenuProps<Row>) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const wrapRef = useRef<HTMLDivElement | null>(null);
  const triggerRef = useRef<HTMLButtonElement | null>(null);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return;
      setOpen(false);
      triggerRef.current?.focus();
    };
    const onPointer = (e: PointerEvent) => {
      if (!wrapRef.current?.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener('keydown', onKey);
    document.addEventListener('pointerdown', onPointer);
    return () => {
      document.removeEventListener('keydown', onKey);
      document.removeEventListener('pointerdown', onPointer);
    };
  }, [open]);

  return (
    <div className="dropdown" ref={wrapRef}>
      <button
        ref={triggerRef}
        type="button"
        className="btn btn-sm btn-outline-secondary"
        onClick={() => setOpen((o) => !o)}
        aria-expanded={open}
        aria-haspopup="true"
      >
        {t('table.columns')}
      </button>
      <ul
        className={`dropdown-menu ${open ? 'show' : ''}`}
        style={{ minWidth: 200 }}
        aria-label={t('table.columnsMenu')}
      >
        {columns.map((c) => (
          <li key={c.id}>
            <label className="dropdown-item d-flex align-items-center gap-2">
              <input
                type="checkbox"
                className="form-check-input m-0"
                checked={!hidden[c.id]}
                onChange={() => onToggle(c.id)}
              />
              <span className="small">{c.header}</span>
            </label>
          </li>
        ))}
      </ul>
    </div>
  );
}
