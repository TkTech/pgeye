export const plannerVersions = [19, 18, 17, 16, 15, 14];

export type Settings = Record<string, string>;

export interface PlannerSetting {
  initial: string;
  trials: string[];
}

function trials(initial: string, ...values: string[]): PlannerSetting {
  return { initial, trials: values };
}

// The settings accepted by pgwhatif, with PostgreSQL's per-major defaults.
export function plannerSettings(version: number): Record<string, PlannerSetting> {
  const on = trials('on', 'on', 'off');
  const off = trials('off', 'off', 'on');
  return {
    constraint_exclusion: trials('partition', 'partition', 'on', 'off'),
    work_mem: trials('4MB', '1MB', '4MB', '16MB', '64MB', '256MB'),
    cpu_index_tuple_cost: trials('0.005', '0.001', '0.005', '0.01'),
    cpu_operator_cost: trials('0.0025', '0.001', '0.0025', '0.005'),
    cpu_tuple_cost: trials('0.01', '0.005', '0.01', '0.02'),
    cursor_tuple_fraction: trials('0.1', '0', '0.1', '0.5', '1'),
    effective_cache_size: trials('4GB', '512MB', '1GB', '4GB', '16GB'),
    effective_io_concurrency: trials(version >= 18 ? '16' : '1', '0', '1', '16', '64'),
    enable_async_append: on,
    enable_bitmapscan: on,
    ...(version >= 18 && { enable_distinct_reordering: on }),
    ...(version >= 19 && { enable_eager_aggregate: on }),
    enable_gathermerge: on,
    ...(version >= 17 && { enable_group_by_reordering: on }),
    enable_hashagg: on,
    enable_hashjoin: on,
    enable_incremental_sort: on,
    enable_indexonlyscan: on,
    enable_indexscan: on,
    enable_material: on,
    enable_memoize: on,
    enable_mergejoin: on,
    enable_nestloop: on,
    enable_parallel_append: on,
    enable_parallel_hash: on,
    enable_partition_pruning: on,
    enable_partitionwise_aggregate: off,
    enable_partitionwise_join: off,
    ...(version >= 16 && { enable_presorted_aggregate: on }),
    ...(version >= 18 && { enable_self_join_elimination: on }),
    enable_seqscan: on,
    enable_sort: on,
    enable_tidscan: on,
    from_collapse_limit: trials('8', '1', '4', '8', '16'),
    geqo: on,
    geqo_seed: trials('0', '0', '0.25', '0.5', '0.75', '1'),
    geqo_threshold: trials('12', '2', '6', '12', '18'),
    hash_mem_multiplier: trials(version >= 15 ? '2' : '1', '1', '2', '4', '8'),
    join_collapse_limit: trials('8', '1', '4', '8', '16'),
    max_parallel_workers_per_gather: trials('2', '0', '1', '2', '4', '8'),
    min_parallel_index_scan_size: trials('512kB', '0', '128kB', '512kB', '2MB'),
    min_parallel_table_scan_size: trials('8MB', '0', '1MB', '8MB', '64MB'),
    parallel_leader_participation: on,
    parallel_setup_cost: trials('1000', '0', '100', '1000', '2000'),
    parallel_tuple_cost: trials('0.1', '0.01', '0.1', '0.5'),
    random_page_cost: trials('4', '1', '1.1', '2', '4'),
    ...(version >= 15 && { recursive_worktable_factor: trials('10', '1', '5', '10', '50') }),
    search_path: trials('public', 'public', 'pg_catalog, public', 'pg_catalog'),
    seq_page_cost: trials('1', '0.5', '1', '2'),
  };
}

// Bare pg_settings integers use kB for work_mem and 8 kB blocks for the page settings.
const memoryUnitKB: Record<string, number> = {
  work_mem: 1, effective_cache_size: 8, min_parallel_index_scan_size: 8, min_parallel_table_scan_size: 8,
};

const units: Record<string, number> = { kB: 1, MB: 1024, GB: 1024 ** 2, TB: 1024 ** 3 };

export function numericSetting(key: string, value: string): number | undefined {
  const unit = memoryUnitKB[key];
  if (!unit) {
    const number = Number(value);
    return value.trim() && Number.isFinite(number) ? number : undefined;
  }
  const parts = /^(\d+(?:\.\d+)?)\s*(kB|MB|GB|TB)?$/.exec(value.trim());
  if (!parts) return undefined;
  const kb = Number(parts[1]) * (parts[2] ? units[parts[2]]! : unit);
  return Number.isSafeInteger(kb) ? kb : undefined;
}

export function displaySetting(key: string, value: string): string {
  if (!memoryUnitKB[key]) return value;
  const kb = numericSetting(key, value);
  if (kb === undefined) return value;
  if (!kb) return '0';
  for (const suffix of ['TB', 'GB', 'MB', 'kB']) {
    if (kb % units[suffix]! === 0) return String(kb / units[suffix]!) + suffix;
  }
  return value;
}

export function pathPenaltySetting(key: string, version: number) {
  return version < 18 && key.startsWith('enable_');
}
