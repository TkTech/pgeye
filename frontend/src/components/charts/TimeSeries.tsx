import { useContext, useEffect, useEffectEvent, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import uPlot from 'uplot';
import 'uplot/dist/uPlot.min.css';

import { ChartAnnotationContext, positionAnnotations, RANGE_LANE_HEIGHT, type ChartAnnotation, type AnnotationViewport } from './annotations';
import { ChartNotches } from './ChartNotches';
import { useTimeRangeZoom } from '@/contexts/TimeRangeContext';
import { chartColor } from '@/lib/chartColor';
import { useTheme } from '@/lib/theme';
import { Spinner } from '@/components/common/Spinner';
import { ComparePaneContext } from './comparison';

const daySeconds = 86_400;
// uPlot selects a tick format by interval and appends date context at year and day boundaries.
const timeAxisLabels: uPlot.Axis.TimeValuesConfig = [
  [365 * daySeconds, '{YYYY}'],
  [28 * daySeconds, '{MMM}', '\n{YYYY}'],
  [daySeconds, '{M}/{D}', '\n{YYYY}'],
  [60, '{HH}:{mm}', '\n{M}/{D}/{YY}', null, '\n{M}/{D}'],
  [1, '{HH}:{mm}:{ss}', '\n{M}/{D}/{YY}', null, '\n{M}/{D}'],
  [0, '{HH}:{mm}:{ss}.{fff}', '\n{M}/{D}/{YY}', null, '\n{M}/{D}'],
];

export interface SeriesDef {
  dataKey: string;
  label: string;
  colorIndex: number;
  dashed?: boolean;
  color?: string | undefined;
}

export interface PhaseBand {
  from: number;
  to: number;
  label: string;
  colorIndex: number;
}

interface Props {
  data: Array<Record<string, unknown>>;
  series: SeriesDef[];
  xKey: string;
  onPointClick?: (index: number) => void;
  height?: number;
  yFormatter?: ((n: number) => string) | undefined;
  xFormatter?: (v: unknown) => string;
  tooltipFormatter?: ((n: number) => string) | undefined;
  bands?: PhaseBand[];
  annotations?: readonly ChartAnnotation[];
  showMissingData?: boolean;
  stacked?: boolean | undefined;
  totalKey?: string;
  isLoading?: boolean | undefined;
}

function defaultYFmt(n: number): string {
  if (n === 0) return '0';
  const abs = Math.abs(n);
  if (abs >= 1e9) return `${(n / 1e9).toFixed(1)}G`;
  if (abs >= 1e6) return `${(n / 1e6).toFixed(1)}M`;
  if (abs >= 1e3) return `${(n / 1e3).toFixed(1)}K`;
  return String(Number(n.toPrecision(3)));
}

function cssVar(name: string, fallback: string): string {
  if (typeof window === 'undefined') return fallback;
  const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  return v || fallback;
}

function resolveColor(c: string | undefined, fallback: string): string {
  if (!c) return fallback;
  const m = c.match(/^var\((--[\w-]+)\)$/);
  if (m?.[1]) return cssVar(m[1], fallback);
  return c;
}

interface GapRun { from: number; to: number; }

function findGaps(xs: number[], cols: (number | null)[][]): GapRun[] {
  const out: GapRun[] = [];
  let start: number | null = null;
  let prev = 0;
  for (const [i, x] of xs.entries()) {
    const allNull = cols.every((c) => c[i] == null);
    if (allNull) {
      if (start === null) start = x;
      prev = x;
    } else if (start !== null) {
      out.push({ from: start, to: prev });
      start = null;
    }
  }
  if (start !== null) out.push({ from: start, to: prev });
  return out;
}

function findIsolated(col: (number | null)[]): number[] {
  const out: number[] = [];
  for (let i = 0; i < col.length; i++) {
    if (col[i] == null) continue;
    const prevNull = i === 0 || col[i - 1] == null;
    const nextNull = i === col.length - 1 || col[i + 1] == null;
    if (prevNull && nextNull) out.push(i);
  }
  return out;
}

export function TimeSeries({
  data,
  series,
  xKey,
  onPointClick,
  height = 240,
  yFormatter = defaultYFmt,
  xFormatter,
  tooltipFormatter,
  bands,
  annotations,
  showMissingData = true,
  stacked = false,
  totalKey,
  isLoading = false,
}: Props) {
  const { t } = useTranslation();
  const { theme } = useTheme();
  const zoom = useTimeRangeZoom();
  const zoomable = zoom !== null;
  const pane = useContext(ComparePaneContext);
  const comparing = pane !== null;
  const zoomShiftMs = pane?.zoomShiftMs ?? 0;
  const peerLo = pane?.peerExtent?.[0];
  const peerHi = pane?.peerExtent?.[1];
  const reportExtent = pane?.reportExtent;
  const containerRef = useRef<HTMLDivElement>(null);
  const tooltipRef = useRef<HTMLDivElement>(null);
  const plotRef = useRef<uPlot | null>(null);
  const [soloed, setSoloed] = useState<string | null>(null);
  const [hovered, setHovered] = useState<string | null>(null);

  const [stableSeries, setStableSeries] = useState(series);
  if (series !== stableSeries && JSON.stringify(series) !== JSON.stringify(stableSeries)) {
    setStableSeries(series);
  }

  const allSeries = useMemo<SeriesDef[]>(() => {
    if (!stacked) return stableSeries;
    return [
      ...stableSeries.filter((s) => !s.dashed),
      ...stableSeries.filter((s) => s.dashed),
    ];
  }, [stableSeries, stacked]);

  const { plotData, barBounds, tooltipTotals, gaps, isolated, extentLo, extentHi } = useMemo(() => {
    const xs: number[] = [];
    const columns = allSeries.map((series) => ({
      series,
      values: [] as (number | null)[],
      bottom: [] as number[],
      top: [] as (number | null)[],
    }));
    const tooltipTotals: (number | null)[] = [];
    let lo = Infinity;
    let hi = -Infinity;
    for (const row of data) {
      const x = Number(row[xKey]) / 1000;
      xs.push(x);
      let bottom = 0;
      let hasBar = false;
      columns.forEach(({ series: s, values, bottom: bottoms, top }) => {
        const v = row[s.dataKey];
        const value = v == null ? null : Number(v);
        values.push(value);
        const visible = soloed === null || soloed === s.dataKey;
        if (stacked && !s.dashed) {
          bottoms.push(bottom);
          top.push(value === null ? null : bottom + value);
          if (visible && value !== null) {
            bottom += value;
            hasBar = true;
          }
        }
        if (value !== null && (!stacked || visible)) {
          lo = Math.min(lo, value);
          hi = Math.max(hi, value);
        }
      });
      if (stacked) {
        if (hasBar) hi = Math.max(hi, bottom);
        const total = totalKey ? row[totalKey] : hasBar ? bottom : null;
        tooltipTotals.push(total == null || soloed !== null ? null : Number(total));
      }
    }
    const cols = columns.map((column) => column.values);
    const realCols = columns.filter((column) => !column.series.dashed).map((column) => column.values);
    const gapRuns = showMissingData ? findGaps(xs, realCols) : [];
    const isolatedSets = cols.map(findIsolated);
    return {
      extentLo: lo,
      extentHi: hi,
      plotData: [xs, ...cols] as uPlot.AlignedData,
      barBounds: columns,
      tooltipTotals,
      gaps: gapRuns,
      isolated: isolatedSets,
    };
  }, [data, allSeries, xKey, showMissingData, stacked, totalKey, soloed]);

  const gapsRef = useRef(gaps);
  const boundsRef = useRef(barBounds);
  const stackMaxRef = useRef(extentHi);
  const totalsRef = useRef(tooltipTotals);
  const inherited = useContext(ChartAnnotationContext);
  const events = annotations ?? inherited[pane?.period ?? 'current'];
  const annotationLane = annotations !== undefined || inherited.enabled;
  const [viewport, setViewport] = useState<AnnotationViewport | null>(null);
  const annotationLayout = useMemo(() => viewport && positionAnnotations(events, viewport), [events, viewport]);
  const rangeLanes = annotationLayout?.ranges.reduce((n, marker) => Math.max(n, (marker.lane ?? 0) + 1), 0) ?? 0;
  const rangeStripHeight = rangeLanes * RANGE_LANE_HEIGHT;
  const axisExtra = useRef(0);
  const measureAnnotations = useEffectEvent((plot: uPlot) => {
    const parent = plot.over.parentElement;
    const { min, max } = plot.scales.x ?? {};
    if (!parent || !events.length || min == null || max == null || !Number.isFinite(min) || !Number.isFinite(max)) return;
    const { offsetLeft: left, offsetTop: top, clientWidth: width, clientHeight: height } = plot.over;
    setViewport(old => old && old.parent === parent && old.left === left && old.top === top
      && old.width === width && old.height === height && old.min === min * 1000 && old.max === max * 1000 ? old
      : { parent, left, top, width, height, min: min * 1000, max: max * 1000 });
  });
  const hasAnnotations = events.length > 0;
  useEffect(() => {
    if (hasAnnotations && plotRef.current) measureAnnotations(plotRef.current);
  }, [hasAnnotations]);
  const bandsRef = useRef<PhaseBand[]>(bands ?? []);
  const isolatedRef = useRef(isolated);
  const tooltipFmtRef = useRef(tooltipFormatter);
  const yFmtRef = useRef(yFormatter);
  const xFmtRef = useRef(xFormatter);
  const zoomRef = useRef(zoom);
  const zoomShiftRef = useRef(zoomShiftMs);
  const peerRef = useRef<[number, number] | null>(null);
  useEffect(() => { gapsRef.current = gaps; }, [gaps]);
  useEffect(() => { stackMaxRef.current = extentHi; }, [extentHi]);
  useEffect(() => { totalsRef.current = tooltipTotals; }, [tooltipTotals]);
  useEffect(() => { boundsRef.current = barBounds; }, [barBounds]);
  useEffect(() => { bandsRef.current = bands ?? []; }, [bands]);
  useEffect(() => { isolatedRef.current = isolated; }, [isolated]);
  useEffect(() => { tooltipFmtRef.current = tooltipFormatter; }, [tooltipFormatter]);
  useEffect(() => { yFmtRef.current = yFormatter; }, [yFormatter]);
  useEffect(() => { xFmtRef.current = xFormatter; }, [xFormatter]);
  useEffect(() => { zoomRef.current = zoom; }, [zoom]);
  useEffect(() => { zoomShiftRef.current = zoomShiftMs; }, [zoomShiftMs]);
  useEffect(() => {
    peerRef.current = peerLo !== undefined && peerHi !== undefined ? [peerLo, peerHi] : null;
  }, [peerLo, peerHi]);
  useEffect(() => {
    reportExtent?.(Number.isFinite(extentLo) ? [extentLo, extentHi] : null);
  }, [reportExtent, extentLo, extentHi]);

  const opts = useMemo<uPlot.Options>(() => {
    const chartFont = `12px ${getComputedStyle(document.body).fontFamily}`;
    const axisColor = cssVar('--pg-chart-axis', theme === 'dark' ? '#94a3b8' : '#64748b');
    const gapFill = cssVar('--pg-chart-gap-fill', 'rgba(15,23,42,0.06)');
    const colors = allSeries.map((s) => resolveColor(s.color, chartColor(s.colorIndex)));
    const drawBars: uPlot.Series.PathBuilder = (plot, si, first, last) => {
      const bounds = boundsRef.current[si - 1];
      if (!bounds || !uPlot.paths.bars) return null;
      return uPlot.paths.bars({
        size: [0.8, 48],
        disp: {
          y0: { unit: 1, values: () => bounds.bottom },
          y1: { unit: 1, values: () => bounds.top },
        },
      })(plot, si, first, last);
    };

    return {
      width: 100,
      height,
      padding: [annotationLane ? 24 : 8, 8, 0, 0],
      legend: { show: false },
      focus: { alpha: 0.25 },
      cursor: {
        drag: { x: zoomable, y: false, setScale: false },
        sync: {
          key: 'pgeye-page-time',
          scales: ['cursorTime', null],
          filters: { pub: (type) => type === 'mousemove' || type === 'mouseleave' },
        },
        points: { show: !stacked, size: 5 },
        focus: { prox: stacked ? -1 : 30 },
      },
      hooks: {
        setSelect: [
          (u) => {
            const { left, width } = u.select;
            if (width < 4) return;
            const from = u.posToVal(left, 'x') * 1000 + zoomShiftRef.current;
            const to = u.posToVal(left + width, 'x') * 1000 + zoomShiftRef.current;
            u.setSelect({ left: 0, top: 0, width: 0, height: 0 }, false);
            zoomRef.current?.(from, to);
          },
        ],
        drawClear: [
          (u) => {
            const ctx = u.ctx;
            for (const band of bandsRef.current) {
              const x1 = u.valToPos(band.from / 1000, 'x', true);
              const x2 = u.valToPos(band.to / 1000, 'x', true);
              const w = Math.max(1, x2 - x1);
              ctx.save();
              ctx.globalAlpha = 0.1;
              ctx.fillStyle = chartColor(band.colorIndex);
              ctx.fillRect(x1, u.bbox.top, w, u.bbox.height);
              ctx.restore();
              if (w > 44) {
                ctx.save();
                ctx.fillStyle = axisColor;
                ctx.font = chartFont;
                ctx.textAlign = 'center';
                ctx.fillText(band.label, x1 + w / 2, u.bbox.top + 12);
                ctx.restore();
              }
            }
            const g = gapsRef.current;
            if (g.length) {
              ctx.save();
              ctx.fillStyle = gapFill;
              for (const r of g) {
                const x1 = u.valToPos(r.from, 'x', true);
                const x2 = u.valToPos(r.to, 'x', true);
                ctx.fillRect(x1, u.bbox.top, Math.max(1, x2 - x1), u.bbox.height);
              }
              ctx.restore();
            }
          },
        ],
        setCursor: [
          (u) => {
            const tt = tooltipRef.current;
            const container = containerRef.current;
            if (!tt || !container) return;
            const { left, top, idx } = u.cursor;
            if (!u.over.matches(':hover') || left == null || left < 0 || top == null || top < 0 || idx == null) {
              tt.style.display = 'none';
              return;
            }
            const xs = u.data[0];
            const xv = xs[idx];
            if (xv == null) { tt.style.display = 'none'; return; }
            const items: { label: string; value: string; color: string }[] = [];
            for (let si = 1; si < u.series.length; si++) {
              const s = u.series[si];
              if (!s || s.show === false) continue;
              const v = u.data[si]?.[idx];
              if (v == null || Number.isNaN(v)) continue;
              const fmt = tooltipFmtRef.current ?? yFmtRef.current;
              items.push({
                label: String(s.label ?? ''),
                value: fmt(v),
                color: colors[si - 1] ?? axisColor,
              });
            }
            const total = totalsRef.current[idx];
            if (total != null) {
              const fmt = tooltipFmtRef.current ?? yFmtRef.current;
              items.push({ label: t('table.total'), value: fmt(total), color: 'var(--pg-chart-tooltip-fg)' });
            }
            if (!items.length) { tt.style.display = 'none'; return; }
            const xf = xFmtRef.current;
            const xLabel = xf ? xf(xv * 1000) : String(xv);

            tt.textContent = '';
            const header = document.createElement('div');
            header.style.cssText = 'font-weight:600;margin-bottom:2px;';
            header.textContent = xLabel;
            tt.appendChild(header);
            for (const item of items) {
              const row = document.createElement('div');
              row.style.cssText = 'display:flex;justify-content:space-between;gap:12px;';
              const left = document.createElement('span');
              const swatch = document.createElement('span');
              swatch.style.cssText =
                'display:inline-block;width:8px;height:8px;margin-right:6px;vertical-align:middle;';
              swatch.style.background = item.color;
              left.appendChild(swatch);
              left.appendChild(document.createTextNode(item.label));
              const right = document.createElement('span');
              right.textContent = item.value;
              row.appendChild(left);
              row.appendChild(right);
              tt.appendChild(row);
            }
            tt.style.display = 'block';
            const rect = container.getBoundingClientRect();
            const ttRect = tt.getBoundingClientRect();
            let x = left + 12;
            let y = top + 12;
            if (x + ttRect.width > rect.width) x = left - ttRect.width - 12;
            if (y + ttRect.height > rect.height) y = top - ttRect.height - 12;
            tt.style.transform = `translate(${Math.max(0, x)}px, ${Math.max(0, y)}px)`;
          },
        ],
      },
      scales: {
        // Sync on the current period's clock while each pane displays its own timestamps.
        cursorTime: {
          from: 'x',
          range: (_u, min, max) => [min + zoomShiftMs / 1000, max + zoomShiftMs / 1000],
        },
        x: {
          time: true,
          ...(stacked && { range: (u, min, max) => {
            const xs = u.data[0];
            const [first, second] = xs;
            const halfBucket = first !== undefined && second !== undefined ? (second - first) / 2 : 1;
            return [min - halfBucket, max + halfBucket];
          } }),
        },
        ...(stacked && { y: { range: (_u: uPlot, _min: number, max: number) =>
          uPlot.rangeNum(0, Math.max(1, max, stackMaxRef.current, peerRef.current?.[1] ?? 0), 0.08, true) } }),
        ...(!stacked && comparing && { y: { range: (_u: uPlot, min: number | null, max: number | null) => {
          const lo = Math.min(min ?? Infinity, peerRef.current?.[0] ?? Infinity);
          const hi = Math.max(max ?? -Infinity, peerRef.current?.[1] ?? -Infinity);
          return Number.isFinite(lo) && Number.isFinite(hi) ? uPlot.rangeNum(lo, hi, 0.1, true) : [0, 1];
        } } }),
      },
      tzDate: (ts) => uPlot.tzDate(new Date(ts * 1000), 'Etc/UTC'),
      axes: [
        {
          values: timeAxisLabels,
          gap: 5,
          size: () => 50 + axisExtra.current,
          stroke: axisColor,
          grid: { show: false },
          ticks: { show: false },
          font: chartFont,
        },
        {
          stroke: axisColor,
          grid: { show: false },
          ticks: { show: false },
          font: chartFont,
          size: 50,
          values: (_u, splits) => splits.map((s) => yFmtRef.current(s)),
        },
      ],
      series: [
        { label: 'x' },
        ...allSeries.map((s, sIdx) => {
          const bar = stacked && !s.dashed;
          const stroke = colors[sIdx] ?? axisColor;
          return {
            label: s.label,
            stroke,
            ...(bar && { fill: stroke, paths: drawBars }),
            width: bar ? 0 : s.dashed ? 1.25 : 1.5,
            ...(s.dashed && { dash: [5, 4] }),
            spanGaps: false,
            points: {
              show: false,
              filter: () => {
                const indices = isolatedRef.current[sIdx];
                return !bar && indices?.length ? indices : null;
              },
              size: 5,
              fill: stroke,
              stroke,
            },
          } satisfies uPlot.Series;
        }),
      ],
    };
  }, [allSeries, height, theme, stacked, zoomable, comparing, zoomShiftMs, annotationLane, t]);

  const initialData = useEffectEvent(() => plotData);
  const resizePlot = useEffectEvent((plot: uPlot, width: number) => {
    axisExtra.current = rangeStripHeight;
    const axis = plot.axes[0];
    if (axis) axis.gap = 5 + rangeStripHeight;
    plot.setSize({ width, height: height + rangeStripHeight });
  });
  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    const plot = new uPlot({ ...opts, hooks: { ...opts.hooks, draw: [(chart) => measureAnnotations(chart)] } }, initialData(), el);
    plotRef.current = plot;
    const ro = new ResizeObserver(([entry]) => {
      if (entry) resizePlot(plot, entry.contentRect.width);
    });
    ro.observe(el);
    resizePlot(plot, el.clientWidth);
    return () => {
      ro.disconnect();
      plot.destroy();
      plotRef.current = null;
    };
  }, [opts]);

  useEffect(() => {
    if (plotRef.current && containerRef.current) resizePlot(plotRef.current, containerRef.current.clientWidth);
  }, [rangeStripHeight]);

  useEffect(() => {
    const plot = plotRef.current;
    if (!plot || !onPointClick) return;
    let start: MouseEvent | null = null;
    const down = (event: MouseEvent) => { start = event; };
    const click = (event: MouseEvent) => {
      if (!start || Math.hypot(event.clientX - start.clientX, event.clientY - start.clientY) > 3) return;
      const index = plot.posToIdx(event.clientX - plot.over.getBoundingClientRect().left);
      if (index != null) onPointClick(index);
    };
    plot.over.addEventListener('mousedown', down);
    plot.over.addEventListener('click', click);
    return () => {
      plot.over.removeEventListener('mousedown', down);
      plot.over.removeEventListener('click', click);
    };
  }, [opts, onPointClick]);

  useEffect(() => {
    plotRef.current?.setData(plotData);
  }, [plotData, peerLo, peerHi]);

  useEffect(() => {
    const plot = plotRef.current;
    if (!plot) return;
    allSeries.forEach((s, i) => {
      const visible = soloed === null || soloed === s.dataKey;
      plot.setSeries(i + 1, { show: visible });
    });
  }, [soloed, allSeries, opts]);

  useEffect(() => {
    const plot = plotRef.current;
    if (!plot) return;
    if (hovered === null) {
      plot.setSeries(null, { focus: false });
      return;
    }
    const idx = allSeries.findIndex((s) => s.dataKey === hovered);
    if (idx >= 0) plot.setSeries(idx + 1, { focus: true });
  }, [hovered, allSeries]);

  const legendItems = allSeries.map((s) => {
    const color = resolveColor(s.color, chartColor(s.colorIndex));
    const soloDim = soloed !== null && s.dataKey !== soloed;
    const hoverDim = hovered !== null && s.dataKey !== hovered;
    const opacity = soloDim ? 0.4 : hoverDim ? 0.35 : 1;
    return (
      <button
        key={s.dataKey}
        type="button"
        className="pg-legend-item"
        aria-pressed={soloed === s.dataKey}
        onClick={() => setSoloed((cur) => (cur === s.dataKey ? null : s.dataKey))}
        onMouseEnter={() => setHovered(s.dataKey)}
        onMouseLeave={() => setHovered(null)}
        onFocus={() => setHovered(s.dataKey)}
        onBlur={() => setHovered(null)}
        style={{
          opacity,
          textDecoration: soloDim ? 'line-through' : 'none',
          fontWeight: hovered === s.dataKey ? 600 : undefined,
        }}
      >
        <span
          aria-hidden="true"
          style={{
            display: 'inline-block',
            width: 10,
            height: s.dashed ? 2 : 10,
            background: color,
            borderRadius: s.dashed ? 0 : 2,
          }}
        />
        {s.label}
      </button>
    );
  });

  const showLoadingOverlay = isLoading && data.length === 0;

  return (
    <div style={{ width: '100%' }}>
      <div
        ref={containerRef}
        style={{ width: '100%', position: 'relative', minHeight: height }}
      >
        <div
          ref={tooltipRef}
          style={{
            position: 'absolute',
            top: 0,
            left: 0,
            display: 'none',
            pointerEvents: 'none',
            background: 'var(--pg-chart-tooltip-bg)',
            border: '1px solid var(--pg-chart-tooltip-border)',
            color: 'var(--pg-chart-tooltip-fg)',
            padding: '6px 8px',
            fontSize: 12,
            borderRadius: 4,
            whiteSpace: 'nowrap',
            zIndex: 10,
            boxShadow: '0 2px 6px rgba(0,0,0,0.08)',
          }}
        />
        {viewport && annotationLayout && !showLoadingOverlay && <ChartNotches layout={annotationLayout} viewport={viewport} />}
        {showLoadingOverlay ? (
          <div
            style={{
              position: 'absolute',
              inset: 0,
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              background: 'var(--pg-chart-tooltip-bg)',
              zIndex: 5,
            }}
          >
            <Spinner size="lg" />
          </div>
        ) : null}
      </div>
      {showLoadingOverlay ? null : (
        <div
          style={{
            display: 'flex',
            flexWrap: 'wrap',
            gap: 12,
            marginTop: 6,
            fontSize: 13,
            color: 'var(--pg-chart-axis)',
          }}
        >
          {legendItems}
        </div>
      )}
    </div>
  );
}
