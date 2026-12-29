import type { CSSProperties } from 'react';

export const chartTooltipStyle = {
  background: 'var(--pg-chart-tooltip-bg)',
  border: '1px solid var(--pg-chart-tooltip-border)',
  color: 'var(--pg-chart-tooltip-fg)',
  padding: '6px 8px',
  fontSize: 12,
  borderRadius: 4,
  boxShadow: '0 2px 6px rgba(0,0,0,0.08)',
} satisfies CSSProperties;

export const rechartsTooltipProps = {
  contentStyle: chartTooltipStyle,
  itemStyle: { color: 'inherit' },
  labelStyle: { color: 'inherit', fontWeight: 600 },
};
