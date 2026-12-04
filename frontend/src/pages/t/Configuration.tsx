import { useMemo, useState } from 'react';
import { useParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';

import { useServerExtensions, useServerSettings } from '@/lib/generated/collection/collection';
import type {
  ExtensionEntry,
  ExtensionsOut,
  SettingRow,
  SettingsOut,
} from '@/lib/generated/models';
import { CardStack } from '@/components/common/CardStack';
import { PageHeader } from '@/components/common/PageHeader';
import { DataTable, type Column, type SortState } from '@/components/common/DataTable';
import { DetailCard } from '@/components/common/DetailCard';
import { EmptyState } from '@/components/common/EmptyState';
import { StatusBadge } from '@/components/common/StatusBadge';
import { fmtRelative } from '@/lib/format';
import { useSorted } from '@/lib/sort';
import { REFETCH } from '@/lib/refetchIntervals';

export default function ConfigurationPage() {
  const { t } = useTranslation();
  const { targetId = '' } = useParams<{ targetId: string }>();

  return (
    <>
      <PageHeader title={t('configuration.title')} />
      <CardStack gap={4}>
        <SettingsSection targetId={targetId} />
        <ExtensionsSection targetId={targetId} />
      </CardStack>
    </>
  );
}

const SETTING_SORT: Record<string, (s: SettingRow) => unknown> = {
  name: (s) => s.name,
  value: (s) => fmtSettingValue(s.value, s.unit),
  boot_val: (s) => s.boot_val,
  source: (s) => s.source,
  category: (s) => s.category,
};

const EXTENSION_SORT: Record<string, (e: ExtensionEntry) => unknown> = {
  name: (e) => e.name,
  version: (e) => e.version,
  schema_name: (e) => e.schema_name,
  database: (e) => `${e.database} ${e.name}`,
};


function SettingsSection({ targetId }: { targetId: string }) {
  const { t } = useTranslation();
  const q = useServerSettings<SettingsOut>(targetId, {
    query: { refetchInterval: REFETCH.CONFIG },
  });
  const [search, setSearch] = useState('');
  const [sort, setSort] = useState<SortState | undefined>({ id: 'name', dir: 'asc' });
  const [showOnlyOverridden, setShowOnlyOverridden] = useState(false);

  const items = useMemo(() => q.data?.items ?? [], [q.data]);

  const filtered = useMemo(() => {
    const needle = search.trim().toLowerCase();
    return items.filter((s) => {
      if (showOnlyOverridden && !s.overridden) return false;
      if (!needle) return true;
      return (
        s.name.toLowerCase().includes(needle) ||
        s.short_desc.toLowerCase().includes(needle) ||
        s.category.toLowerCase().includes(needle)
      );
    });
  }, [items, search, showOnlyOverridden]);

  const rows = useSorted(filtered, sort, SETTING_SORT);

  const columns: Column<SettingRow>[] = useMemo(
    () => [
      {
        id: 'name',
        header: t('configuration.cols.name'),
        sortable: true,
        cell: (s) => (
          <code>
            {s.name}
            {s.overridden ? (
              <span className="visually-hidden"> {t('configuration.labels.overridden')}</span>
            ) : null}
          </code>
        ),
      },
      {
        id: 'value',
        header: t('configuration.cols.value'),
        sortable: true,
        cell: (s) => <code>{fmtSettingValue(s.value, s.unit)}</code>,
      },
      {
        id: 'boot_val',
        header: t('configuration.cols.default'),
        sortable: true,
        cell: (s) =>
          s.boot_val ? (
            <span className="text-secondary">
              <code>{fmtSettingValue(s.boot_val, s.unit)}</code>
            </span>
          ) : (
            '-'
          ),
      },
      {
        id: 'category',
        header: t('configuration.cols.category'),
        sortable: true,
        cell: (s) => (
          <span className="text-secondary">
            {s.category || t('configuration.labels.otherCategory')}
          </span>
        ),
      },
      {
        id: 'source',
        header: t('configuration.cols.source'),
        sortable: true,
        cell: (s) => <span className="text-secondary">{s.source || '-'}</span>,
      },
      {
        id: 'short_desc',
        header: t('configuration.cols.description'),
        cell: (s) => <span className="text-secondary">{s.short_desc || '-'}</span>,
      },
    ],
    [t],
  );

  const overriddenCount = items.filter((s) => s.overridden).length;
  const header = q.data?.sampled_at
    ? t('configuration.labels.settingsSummary', {
        count: items.length,
        overridden: overriddenCount,
        when: fmtRelative(q.data.sampled_at),
      })
    : t('configuration.labels.settingsWaiting');

  return (
    <DetailCard
      title={t('configuration.cards.settings')}
      subtitle={header}
      bodyClassName="p-0"
    >
      <DataTable<SettingRow>
        rows={rows}
        columns={columns}
        rowKey={(s) => s.name}
        sort={sort}
        onSortChange={setSort}
        search={search}
        onSearchChange={setSearch}
        searchPlaceholder={t('configuration.labels.searchSettings')}
        caption={t('configuration.captions.settings')}
        isLoading={q.isLoading}
        isFetching={q.isFetching}
        rowClassName={(s) => (s.overridden ? 'pg-setting-changed' : undefined)}
        toolbarExtra={
          <button
            type="button"
            className={`btn btn-sm ${showOnlyOverridden ? 'btn-warning' : 'btn-outline-secondary'}`}
            onClick={() => setShowOnlyOverridden((v) => !v)}
          >
            {t('configuration.labels.changedOnly')}
          </button>
        }
        emptyState={
          <EmptyState
            title={t('configuration.empty.settingsTitle')}
            body={t('configuration.empty.settingsBody')}
          />
        }
      />
    </DetailCard>
  );
}


function ExtensionsSection({ targetId }: { targetId: string }) {
  const { t } = useTranslation();
  const q = useServerExtensions<ExtensionsOut>(targetId, {
    query: { refetchInterval: REFETCH.CONFIG },
  });
  const [search, setSearch] = useState('');
  const [sort, setSort] = useState<SortState | undefined>({ id: 'database', dir: 'asc' });
  const items = useMemo(() => q.data?.items ?? [], [q.data]);

  const filtered = useMemo(() => {
    const needle = search.trim().toLowerCase();
    if (!needle) return items;
    return items.filter(
      (e) =>
        e.name.toLowerCase().includes(needle) ||
        e.database.toLowerCase().includes(needle) ||
        e.description.toLowerCase().includes(needle),
    );
  }, [items, search]);

  const rows = useSorted(filtered, sort, EXTENSION_SORT);

  const inconsistentVersions = useMemo(() => {
    const versions = new Map<string, Set<string>>();
    for (const e of items) {
      const set = versions.get(e.name) ?? new Set<string>();
      set.add(e.version);
      versions.set(e.name, set);
    }
    return new Set(
      Array.from(versions.entries())
        .filter(([, vs]) => vs.size > 1)
        .map(([name]) => name),
    );
  }, [items]);

  const columns: Column<ExtensionEntry>[] = useMemo(
    () => [
      {
        id: 'database',
        header: t('configuration.cols.database'),
        sortable: true,
        cell: (e) => <span className="text-secondary">{e.database}</span>,
      },
      {
        id: 'name',
        header: t('configuration.cols.extension'),
        sortable: true,
        cell: (e) => <code>{e.name}</code>,
      },
      {
        id: 'version',
        header: t('configuration.cols.version'),
        sortable: true,
        cell: (e) => (
          <>
            <code>{e.version}</code>
            {inconsistentVersions.has(e.name) ? (
              <span title={t('configuration.labels.mixedVersionHint')}>
                <StatusBadge tone="warning" className="ms-2">
                  {t('configuration.labels.mixed')}
                </StatusBadge>
              </span>
            ) : null}
          </>
        ),
      },
      {
        id: 'schema_name',
        header: t('configuration.cols.schema'),
        sortable: true,
        cell: (e) => <span className="text-secondary">{e.schema_name || '-'}</span>,
      },
      {
        id: 'description',
        header: t('configuration.cols.description'),
        cell: (e) => <span className="text-secondary">{e.description || '-'}</span>,
      },
    ],
    [inconsistentVersions, t],
  );

  const databases = new Set(items.map((e) => e.database)).size;
  const header = q.data?.sampled_at
    ? t('configuration.labels.extensionsSummary', {
        count: databases,
        entries: items.length,
        when: fmtRelative(q.data.sampled_at),
      })
    : t('configuration.labels.extensionsWaiting');

  return (
    <DetailCard
      title={t('configuration.cards.extensions')}
      subtitle={header}
      bodyClassName="p-0"
    >
      <DataTable<ExtensionEntry>
        rows={rows}
        columns={columns}
        rowKey={(e) => `${e.database}/${e.name}`}
        sort={sort}
        onSortChange={setSort}
        search={search}
        onSearchChange={setSearch}
        searchPlaceholder={t('configuration.labels.searchExtensions')}
        caption={t('configuration.captions.extensions')}
        isLoading={q.isLoading}
        isFetching={q.isFetching}
        emptyState={
          <EmptyState
            title={t('configuration.empty.extensionsTitle')}
            body={t('configuration.empty.extensionsBody')}
          />
        }
      />
    </DetailCard>
  );
}

function fmtSettingValue(value: string, unit: string): string {
  if (!unit || !value) return value;
  return `${value} ${unit}`;
}
