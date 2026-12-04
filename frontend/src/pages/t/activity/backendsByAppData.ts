import type { BackendsByAppPoint } from '@/lib/generated/models';

export function backendsByAppData(points: BackendsByAppPoint[]) {
  if (points.length === 0) return { data: [], series: [] };
  const bucketMap = new Map<number, Record<string, number | null>>();
  const appTotals = new Map<string, number>();
  for (const p of points) {
    const bucket = new Date(p.bucket).getTime();
    let row = bucketMap.get(bucket);
    if (!row) {
      row = { bucket };
      bucketMap.set(bucket, row);
    }
    row[`app:${p.application_name}`] = p.count;
    appTotals.set(p.application_name, (appTotals.get(p.application_name) ?? 0) + (p.count ?? 0));
  }
  const orderedApps = Array.from(appTotals.entries())
    .sort((a, b) => b[1] - a[1])
    .map(([app]) => app);
  const data = Array.from(bucketMap.values())
    .map((row) => {
      // null, not 0 - a bucket with no agent receipts is a gap.
      for (const app of orderedApps) {
        const key = `app:${app}`;
        if (!(key in row)) row[key] = null;
      }
      return row;
    })
    .sort((a, b) => (a.bucket as number) - (b.bucket as number));
  const series = orderedApps.map((app, i) => ({
    dataKey: `app:${app}`,
    label: app,
    colorIndex: i,
  }));
  return { data, series };
}
