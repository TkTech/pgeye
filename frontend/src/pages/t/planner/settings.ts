import catalog from 'pgwhatif/settings.json' with { type: 'json' };

import type { SnapshotContext } from './engine';

const metadata: Record<number, Record<string, { type: string; default: string; unit: string }>> = catalog;
export const plannerVersions = Object.keys(metadata).map(Number).sort((a, b) => b - a);

export type Settings = Record<string, string>;

export interface PlannerSetting {
  initial: string;
  trials: string[];
}

const presets: Record<string, string[]> = {
  constraint_exclusion: ['partition', 'on', 'off'],
  work_mem: ['1MB', '4MB', '16MB', '64MB', '256MB'],
  cpu_index_tuple_cost: ['0.001', '0.005', '0.01'],
  cpu_operator_cost: ['0.001', '0.0025', '0.005'],
  cpu_tuple_cost: ['0.005', '0.01', '0.02'],
  cursor_tuple_fraction: ['0', '0.1', '0.5', '1'],
  effective_cache_size: ['512MB', '1GB', '4GB', '16GB'],
  effective_io_concurrency: ['0', '1', '16', '64'],
  from_collapse_limit: ['1', '4', '8', '16'],
  geqo_seed: ['0', '0.25', '0.5', '0.75', '1'],
  geqo_threshold: ['2', '6', '12', '18'],
  hash_mem_multiplier: ['1', '2', '4', '8'],
  join_collapse_limit: ['1', '4', '8', '16'],
  max_parallel_workers_per_gather: ['0', '1', '2', '4', '8'],
  min_parallel_index_scan_size: ['0', '128kB', '512kB', '2MB'],
  min_parallel_table_scan_size: ['0', '1MB', '8MB', '64MB'],
  parallel_setup_cost: ['0', '100', '1000', '2000'],
  parallel_tuple_cost: ['0.01', '0.1', '0.5'],
  random_page_cost: ['1', '1.1', '2', '4'],
  recursive_worktable_factor: ['1', '5', '10', '50'],
  search_path: ['public', 'pg_catalog, public', 'pg_catalog'],
  seq_page_cost: ['0.5', '1', '2'],
  IntervalStyle: ['postgres', 'postgres_verbose', 'sql_standard', 'iso_8601'],
  DateStyle: ['ISO, MDY', 'ISO, DMY', 'ISO, YMD'],
  TimeZone: ['GMT', 'America/New_York', 'Europe/London'],
  timezone_abbreviations: ['Default', 'Australia', 'India'],
};

export function plannerSettings(version: number): Record<string, PlannerSetting> {
  return Object.fromEntries(Object.entries(metadata[version] ?? {}).map(([name, setting]) => [
    name, {
      initial: displaySetting(version, name, setting.default),
      trials: setting.type === 'bool' ? [setting.default, setting.default === 'on' ? 'off' : 'on'] : presets[name] ?? [setting.default],
    },
  ]));
}

export function settingValue(version: number, key: string, settings: Settings, initial: string, context: SnapshotContext = {}): string | undefined {
  const unknown = ((key === 'TimeZone' || key === 'timezone_abbreviations') && context.require_session_timezone) || (key === 'DateStyle' && context.require_session_datestyle) || (key === 'IntervalStyle' && context.require_session_intervalstyle);
  const value = settings[key] ?? (unknown ? undefined : initial);
  return value === undefined ? undefined : displaySetting(version, key, value);
}

function memoryUnitKB(version: number, key: string) {
  const unit = metadata[version]?.[key]?.unit;
  return unit === 'kB' ? 1 : unit === '8kB' ? 8 : undefined;
}

const units: Record<string, number> = { kB: 1, MB: 1024, GB: 1024 ** 2, TB: 1024 ** 3 };

export function numericSetting(version: number, key: string, value: string): number | undefined {
  const unit = memoryUnitKB(version, key);
  if (!unit) {
    const number = Number(value);
    return value.trim() && Number.isFinite(number) ? number : undefined;
  }
  const parts = /^(\d+(?:\.\d+)?)\s*(kB|MB|GB|TB)?$/.exec(value.trim());
  if (!parts) return undefined;
  const kb = Number(parts[1]) * (parts[2] ? units[parts[2]]! : unit);
  return Number.isSafeInteger(kb) ? kb : undefined;
}

export function displaySetting(version: number, key: string, value: string): string {
  if (!memoryUnitKB(version, key)) return value;
  const kb = numericSetting(version, key, value);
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
