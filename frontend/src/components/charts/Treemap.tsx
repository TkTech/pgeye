import { ResponsiveContainer, Tooltip, Treemap as RTreemap } from 'recharts';
import { fmtBytes } from '@/lib/format';
import { chartColorVar } from '@/lib/chartColor';
import { useTranslation } from 'react-i18next';

export interface TreemapNode {
  name: string;
  size: number;
  detail?: string | undefined;
  payload?: unknown;
  [key: string]: unknown;
}

interface Props {
  data: TreemapNode[];
  onSelect?: ((node: TreemapNode) => void) | undefined;
  height?: number;
  formatValue?: (n: number) => string;
}

interface TileProps {
  x?: number;
  y?: number;
  width?: number;
  height?: number;
  index?: number;
  name?: string;
  size?: number;
  detail?: string | undefined;
  payload?: unknown;
  formatValue: (n: number) => string;
  onSelect?: ((node: TreemapNode) => void) | undefined;
}

function Tile(props: TileProps) {
  const {
    x = 0,
    y = 0,
    width = 0,
    height = 0,
    index = 0,
    name = '',
    size = 0,
    detail,
    formatValue,
    onSelect,
  } = props;
  const fill = `var(${chartColorVar(index)})`;
  const showLabel = width > 64 && height > 28;
  const showDetail = showLabel && height > 50;
  return (
    <g
      onClick={onSelect ? () => onSelect({ name, size, detail, payload: props.payload }) : undefined}
      style={{ cursor: onSelect ? 'pointer' : 'default' }}
    >
      <rect
        x={x}
        y={y}
        width={width}
        height={height}
        fill={fill}
        fillOpacity={0.85}
        stroke="var(--pg-treemap-stroke)"
        strokeWidth={1}
      />
      {showLabel ? (
        <text
          x={x + 8}
          y={y + 18}
          fill="#fff"
          stroke="rgba(0,0,0,0.55)"
          strokeWidth={3}
          paintOrder="stroke"
          fontSize={12}
          fontWeight={600}
          style={{ pointerEvents: 'none' }}
        >
          {truncate(name, Math.floor(width / 7))}
        </text>
      ) : null}
      {showDetail ? (
        <text
          x={x + 8}
          y={y + 34}
          fill="#fff"
          stroke="rgba(0,0,0,0.55)"
          strokeWidth={2.5}
          paintOrder="stroke"
          fontSize={11}
          style={{ pointerEvents: 'none' }}
        >
          {detail ?? formatValue(size)}
        </text>
      ) : null}
    </g>
  );
}

export function Treemap({ data, onSelect, height = 380, formatValue = fmtBytes }: Props) {
  const { t } = useTranslation();

  if (!data?.length) {
    return <div className="pg-empty">{t('table.noData')}</div>;
  }

  return (
    <ResponsiveContainer width="100%" height={height}>
      <RTreemap
        data={data}
        dataKey="size"
        stroke="var(--pg-treemap-stroke)"
        isAnimationActive={false}
        content={<Tile formatValue={formatValue} onSelect={onSelect} />}
      >
        <Tooltip
          contentStyle={{
            background: 'var(--pg-chart-tooltip-bg)',
            border: '1px solid var(--pg-chart-tooltip-border)',
            color: 'var(--pg-chart-tooltip-fg)',
            fontSize: 12,
            padding: '6px 8px',
          }}
          itemStyle={{ color: 'var(--pg-chart-tooltip-fg)' }}
          labelStyle={{ color: 'var(--pg-chart-tooltip-fg)' }}
          formatter={
            ((value: unknown, _name: unknown, item: { payload?: TreemapNode }) => [
              formatValue(Number(value)),
              item?.payload?.name ?? '',
            ]) as never
          }
          separator=": "
        />
      </RTreemap>
    </ResponsiveContainer>
  );
}

function truncate(s: string, n: number): string {
  if (n <= 1) return '';
  return s.length > n ? `${s.slice(0, Math.max(1, n - 1))}…` : s;
}
