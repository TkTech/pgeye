const intCompact = new Intl.NumberFormat(undefined, {
  notation: 'compact',
  maximumFractionDigits: 1,
});
const intFull = new Intl.NumberFormat();
const pctFmt = new Intl.NumberFormat(undefined, {
  style: 'percent',
  maximumFractionDigits: 1,
});

const costFormat = new Intl.NumberFormat(undefined, { maximumFractionDigits: 2 });
export const fmtCost = (value: number) => costFormat.format(value);

export function fmtInt(value: number | null | undefined): string {
  if (value === null || value === undefined) return '-';
  return intFull.format(value);
}

export function fmtCompact(value: number | null | undefined): string {
  if (value === null || value === undefined) return '-';
  return intCompact.format(value);
}

export function fmtBytes(value: number | null | undefined): string {
  if (value === null || value === undefined) return '-';
  if (value === 0) return '0 B';
  const units = ['B', 'KB', 'MB', 'GB', 'TB', 'PB'];
  const exponent = Math.floor(Math.log(Math.abs(value)) / Math.log(1024));
  const i = Math.max(0, Math.min(exponent, units.length - 1));
  const n = value / Math.pow(1024, i);
  const formatted = n < 10 ? n.toFixed(1) : n.toFixed(0);
  return `${formatted} ${units[i]}`;
}

export function fmtMs(value: number | null | undefined): string {
  if (value === null || value === undefined) return '-';
  if (value < 1) return `${value.toFixed(2)} ms`;
  if (value < 1000) return `${value.toFixed(0)} ms`;
  const s = value / 1000;
  if (s < 60) return `${s.toFixed(2)} s`;
  const m = s / 60;
  if (m < 60) return `${m.toFixed(1)} min`;
  return `${(m / 60).toFixed(1)} h`;
}

export function fmtPct(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return '-';
  return pctFmt.format(value);
}

export function fmtAxisTime(
  v: unknown,
  windowMinutes: number = 60 * 24,
): string {
  const d = new Date(typeof v === 'number' ? v : String(v));
  if (Number.isNaN(d.getTime())) return '';
  if (windowMinutes <= 60 * 24) {
    return d.toLocaleTimeString(undefined, {
      hour: '2-digit',
      minute: '2-digit',
      timeZone: 'UTC',
    });
  }
  if (windowMinutes <= 60 * 24 * 7) {
    return d.toLocaleString(undefined, {
      month: 'short',
      day: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
      timeZone: 'UTC',
    });
  }
  return d.toLocaleDateString(undefined, {
    month: 'short',
    day: 'numeric',
    timeZone: 'UTC',
  });
}

export function fmtWindow(minutes: number): string {
  if (minutes < 60) return `${minutes}m`;
  if (minutes % 60 === 0 && minutes <= 2880) return `${minutes / 60}h`;
  const parts = [
    minutes >= 1440 ? `${Math.floor(minutes / 1440)}d` : '',
    minutes % 1440 >= 60 ? `${Math.floor((minutes % 1440) / 60)}h` : '',
    minutes % 60 ? `${minutes % 60}m` : '',
  ];
  return parts.filter(Boolean).join(' ');
}

const utcDay = new Intl.DateTimeFormat(undefined, { month: 'short', day: 'numeric', timeZone: 'UTC' });
const utcTime = new Intl.DateTimeFormat(undefined, { hour: 'numeric', minute: '2-digit', timeZone: 'UTC' });

const utcSample = new Intl.DateTimeFormat(undefined, {
  month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit', second: '2-digit',
  timeZone: 'UTC', timeZoneName: 'short',
});

export function fmtSampleTime(iso: string): string {
  return utcSample.format(new Date(iso));
}

export function fmtInstant(ms: number): string {
  return `${utcDay.format(ms)}, ${utcTime.format(ms)}`;
}

export function fmtSpan(from: number, to: number): string {
  const sameDay = utcDay.format(from) === utcDay.format(to);
  return `${fmtInstant(from)} - ${sameDay ? utcTime.format(to) : fmtInstant(to)}`;
}

export function fmtRelative(iso: string | Date | null | undefined): string {
  if (iso === null || iso === undefined) return '-';
  const date = typeof iso === 'string' ? new Date(iso) : iso;
  if (Number.isNaN(date.getTime())) return '-';
  const diff = Date.now() - date.getTime();
  const future = diff < 0;
  const s = Math.round(Math.abs(diff) / 1000);
  const rel = (n: number, unit: string) => (future ? `in ${n}${unit}` : `${n}${unit} ago`);
  if (s < 60) return future ? (s <= 1 ? 'in a moment' : `in ${s}s`) : s <= 1 ? 'just now' : `${s}s ago`;
  const m = Math.round(s / 60);
  if (m < 60) return rel(m, 'm');
  const h = Math.round(m / 60);
  if (h < 24) return rel(h, 'h');
  const d = Math.round(h / 24);
  if (d < 30) return rel(d, 'd');
  return date.toLocaleDateString(undefined, {
    month: 'short',
    day: 'numeric',
    timeZone: 'UTC',
  });
}

export function fmtDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined) return '-';
  if (seconds < 1) return '<1s';
  if (seconds < 60) return `${Math.round(seconds)}s`;
  const m = Math.floor(seconds / 60);
  const s = Math.round(seconds % 60);
  if (m < 60) return s ? `${m}m ${s}s` : `${m}m`;
  const h = Math.floor(m / 60);
  const rm = m % 60;
  if (h < 24) return rm ? `${h}h ${rm}m` : `${h}h`;
  const d = Math.floor(h / 24);
  const rh = h % 24;
  return rh ? `${d}d ${rh}h` : `${d}d`;
}
