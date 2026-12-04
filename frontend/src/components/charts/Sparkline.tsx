import { useEffect, useRef } from 'react';
import uPlot from 'uplot';
import 'uplot/dist/uPlot.min.css';

import { chartColor } from '@/lib/chartColor';
import { useTheme } from '@/lib/theme';

export function Sparkline({
  values,
  width = 68,
  height = 20,
  colorIndex = 4,
  ariaLabel,
  fill = false,
}: {
  values: number[];
  width?: number;
  height?: number;
  colorIndex?: number;
  ariaLabel?: string;
  fill?: boolean;
}) {
  const { theme } = useTheme();
  const ref = useRef<HTMLDivElement>(null);
  const drawable = values.length >= 2;

  useEffect(() => {
    const el = ref.current;
    if (!el || !drawable) return;
    const xs = values.map((_, i) => i);
    const opts: uPlot.Options = {
      width: Math.max(1, fill ? el.clientWidth : width),
      height: Math.max(1, fill ? el.clientHeight : height),
      cursor: { show: false },
      legend: { show: false },
      scales: { x: { time: false } },
      axes: [{ show: false }, { show: false }],
      padding: [2, 1, 2, 1],
      series: [{}, { stroke: chartColor(colorIndex), width: 1.25, points: { show: false } }],
    };
    const plot = new uPlot(opts, [xs, values] as uPlot.AlignedData, el);
    let ro: ResizeObserver | undefined;
    if (fill) {
      ro = new ResizeObserver(([entry]) => {
        if (!entry) return;
        plot.setSize({
          width: Math.max(1, entry.contentRect.width),
          height: Math.max(1, entry.contentRect.height),
        });
      });
      ro.observe(el);
    }
    return () => {
      ro?.disconnect();
      plot.destroy();
    };
  }, [values, width, height, colorIndex, theme, drawable, fill]);

  if (!drawable) {
    return fill ? null : <span style={{ display: 'inline-block', width }} aria-hidden="true" />;
  }
  return (
    <div
      ref={ref}
      style={fill ? { width: '100%', height: '100%' } : { width, height, display: 'inline-block' }}
      role={fill ? undefined : 'img'}
      aria-label={fill ? undefined : ariaLabel}
    />
  );
}
