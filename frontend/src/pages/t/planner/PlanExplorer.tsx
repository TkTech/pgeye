import { useId, useMemo, useRef, useState, type CSSProperties, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { ArrowDownUp, Database, Flame, Focus, GitFork, Minus, Network, Plus, Workflow } from 'lucide-react';
import { CopyButton } from '@/components/common/CopyButton';
import { DetailCard } from '@/components/common/DetailCard';
import type { PlanResult, SourceSpan } from './engine';
import { usePlanCamera } from './usePlanCamera';
import { DecisionTrace } from './DecisionTrace';
import { RelatedSql } from './RelatedSql';
import { cardHeight, cardWidth, executionTime, operationFamily, planLayout, relatedRanges, sourceRanges,
  type Metric, type Operation } from './layout';

const icons = { scan: Database, join: GitFork, shape: ArrowDownUp, flow: Workflow };
const format = (n: number | undefined) => n == null ? '—' : n.toLocaleString(undefined, { maximumFractionDigits: 2 });
const emptySpans: SourceSpan[] = [];

export interface PlanChoice { key: string; title: string; document: PlanResult['explain'][number]; result?: PlanResult }

export function PlanExplorer({ plans, sql, spans = emptySpans, actions }: {
  plans: PlanChoice[]; sql: string; spans?: SourceSpan[] | undefined; actions: ReactNode;
}) {
  const { t } = useTranslation();
  const tabId = useId();
  const [sidebar, setSidebar] = useState<'details' | 'decisions'>('details');
  const [choice, setChoice] = useState(plans.at(-1)!.key);
  const model = plans.find(p => p.key === choice) ?? plans.at(-1)!;
  const exportJson = useMemo(() => JSON.stringify([model.document], null, 2), [model.document]);
  const [view, setView] = useState<'tree' | 'flame'>('tree');
  const [requestedMetric, setMetric] = useState<Metric>('cost');
  const metric = requestedMetric === 'time' && executionTime(model.document.Plan) != null ? 'time' : 'cost';
  const [picked, setPicked] = useState('0');
  const [hover, setHover] = useState<string>();
  const layout = useMemo(() => planLayout(model.document.Plan, metric), [model.document.Plan, metric]);
  const active = layout.operations.find(op => op.id === (hover ?? picked)) ?? layout.operations[0]!;
  const ranges = useMemo(() => sourceRanges(sql, spans), [sql, spans]);
  const matches = relatedRanges(active, ranges).sort((a, b) => a.start - b.start);
  const caption = (op: Operation) => String(op.node['Index Name'] ?? op.node['Relation Name'] ??
    op.node['CTE Name'] ?? op.node['Join Type'] ?? op.node.Strategy ?? '');
  const viewport = useRef<HTMLDivElement>(null);
  const camera = usePlanCamera(viewport, view === 'tree', layout.width, layout.height);
  const metricLabel = metric === 'time' ? t('planner.executionTime') : t('planner.totalCost');
  const amount = (op: Operation) => metric === 'time'
    ? t('planner.milliseconds', { value: format(executionTime(op.node)) }) : format(op.node['Total Cost']);
  const props = Object.entries(active.node).filter(([k]) => k !== 'Plans' && k !== 'Node Type');
  function selectPlan(key: string) {
    setChoice(key); setHover(undefined); setPicked('0'); camera.reset();
  }
  function nodeProps(op: Operation) {
    return {
      'aria-label': op.node['Node Type'] + ' ' + caption(op) + ' · ' + metricLabel + ' ' + amount(op),
      'aria-pressed': picked === op.id,
      'data-family': operationFamily(op.node),
      'data-active': active.id === op.id,
      onClick: () => setPicked(op.id),
      onMouseEnter: () => setHover(op.id),
      onMouseLeave: () => setHover(undefined),
      onFocus: () => setHover(op.id),
      onBlur: () => setHover(undefined),
    };
  }
  const viewSwitch = <div className="btn-group btn-group-sm" role="group" aria-label={t('planner.view')}>
    {(['tree', 'flame'] as const).map(v => {
      const Icon = v === 'tree' ? Network : Flame;
      return <button type="button" key={v} className={'btn btn-outline-secondary' + (view === v ? ' active' : '')}
        aria-pressed={view === v} onClick={() => { setView(v); setHover(undefined); }}>
        <Icon size={15} aria-hidden="true" /> {v === 'tree' ? t('planner.nodeGraph') : t('planner.flame')}
      </button>;
    })}
  </div>;

  return <DetailCard title={t('planner.explorer')} actions={<>{actions}{viewSwitch}</>} bodyClassName="p-0">
    <div className="pg-plan-variants" role="group" aria-label={t('planner.results')}>
      {plans.map(p => <button type="button" className="pg-plan-variant" key={p.key} aria-pressed={model.key === p.key}
        onClick={() => selectPlan(p.key)}>
        <span className="fw-semibold">{p.title}</span>
        <span className="small text-secondary">{t('planner.variantMetrics', {
          cost: format(p.document.Plan['Total Cost']), rows: format(p.document.Plan['Plan Rows']),
        })}</span>
      </button>)}
    </div>
    <div className="pg-plan-workspace">
      <div className="pg-plan-chart">
        <div className="pg-plan-tools">
          <span className="small text-secondary">{t('planner.nodeCount', { count: layout.operations.length })}</span>
          {view === 'flame' && executionTime(model.document.Plan) != null &&
            <select className="form-select form-select-sm w-auto" aria-label={t('planner.flameMetric')} value={metric}
              onChange={e => setMetric(e.target.value === 'time' ? 'time' : 'cost')}>
              <option value="cost">{t('planner.totalCost')}</option><option value="time">{t('planner.executionTime')}</option>
            </select>}
          {view === 'tree' && <div className="btn-group btn-group-sm ms-auto">
            <button className="btn btn-outline-secondary" aria-label={t('planner.zoomOut')} title={t('planner.zoomOut')}
              onClick={() => camera.zoom(1 / 1.25)}><Minus size={14} /></button>
            <button className="btn btn-outline-secondary" aria-label={t('planner.fit')} title={t('planner.fit')}
              onClick={camera.fit}><Focus size={14} /></button>
            <button className="btn btn-outline-secondary" aria-label={t('planner.zoomIn')} title={t('planner.zoomIn')}
              onClick={() => camera.zoom(1.25)}><Plus size={14} /></button>
          </div>}
        </div>
        <div ref={viewport} className={'pg-plan-viewport ' + (view === 'tree' ? 'pg-plan-grid' : '')}
          onPointerDown={camera.start} onPointerMove={camera.move} onLostPointerCapture={camera.end}>
          {view === 'tree' ? <div className="pg-plan-stage" style={{ width: layout.width, height: layout.height,
            transform: `translate(${camera.camera.x}px, ${camera.camera.y}px) scale(${camera.camera.scale})` }}>
              <svg aria-hidden="true" width={layout.width} height={layout.height} className="pg-plan-links">
                {layout.operations.map(op => {
                  if (!op.parent) return null;
                  const x = op.parent.x + cardWidth / 2, y = op.parent.y + cardHeight;
                  const end = op.x + cardWidth / 2, mid = (y + op.y) / 2;
                  return <path key={op.id} d={`M ${x} ${y} C ${x} ${mid}, ${end} ${mid}, ${end} ${op.y}`}
                    data-active={op.id === active.id || op.parent.id === active.id}
                    strokeDasharray={['InitPlan', 'SubPlan'].includes(String(op.node['Parent Relationship'])) ? '5 4' : undefined} />;
                })}
              </svg>
              {layout.operations.map(op => {
                const Icon = icons[operationFamily(op.node)];
                return <button type="button" key={op.id} {...nodeProps(op)} className="pg-plan-operation" title={[op.node['Node Type'], caption(op)].filter(Boolean).join(' · ')}
                  style={{ top: op.y, left: op.x, width: cardWidth, height: cardHeight }}>
                  <span className="pg-plan-opname"><Icon size={14} aria-hidden="true" /><span>{op.node['Node Type']}</span></span>
                  <span className="pg-plan-caption font-mono">{caption(op) || t('planner.tableRows', { rows: format(op.node['Plan Rows']) })}</span>
                  <span className="pg-plan-measure">{metricLabel} <strong>{amount(op)}</strong></span>
                </button>;
              })}
          </div> : <div className="pg-plan-flames" style={{ height: 30 + 42 * layout.levels }}>
            {layout.operations.map(op => <button type="button" key={op.id} {...nodeProps(op)} className="pg-plan-bar"
              title={op.node['Node Type'] + ' · ' + amount(op)}
              style={{ top: 14 + op.depth * 42, left: (100 * op.start) + '%', width: (100 * op.width) + '%' } as CSSProperties}>
              <strong>{op.node['Node Type']}</strong> <span>{amount(op)}</span>
            </button>)}
          </div>}
        </div>
        {view === 'flame' && <div className="pg-plan-legend small text-secondary">{metric === 'time' ? t('planner.flameTimeHint') : t('planner.flameCostHint')}</div>}
      </div>
      <aside className="pg-plan-inspector" aria-label={t('planner.nodeDetails')}>
        <div className="nav nav-tabs pg-plan-inspector-tabs" role="tablist" aria-label={t('planner.inspector')}>
          {(['details', 'decisions'] as const).map(tab => <button type="button" role="tab" key={tab}
            className={'nav-link' + (sidebar === tab ? ' active' : '')} id={tabId + tab}
            aria-selected={sidebar === tab} aria-controls={tabId + tab + '-panel'} tabIndex={sidebar === tab ? 0 : -1}
            onClick={() => setSidebar(tab)} onKeyDown={e => {
              if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(e.key)) return;
              e.preventDefault();
              const next = e.key === 'Home' ? 'details' : e.key === 'End' ? 'decisions' : tab === 'details' ? 'decisions' : 'details';
              setSidebar(next); document.getElementById(tabId + next)?.focus();
            }}>{tab === 'details' ? t('planner.sqlAndDetails') : t('planner.decisionTree')}</button>)}
        </div>
        <section role="tabpanel" className="pg-plan-inspector-panel" hidden={sidebar !== 'details'}
          id={tabId + 'details-panel'} aria-labelledby={tabId + 'details'}>
        {sql && <RelatedSql sql={sql} ranges={ranges} active={matches} />}
        <div className="pg-plan-inspector-detail">
        <h3 className="h6 mb-1 text-break">{active.node['Node Type']}</h3>
        {caption(active) && <div className="font-mono small text-secondary text-break">{caption(active)}</div>}
        <dl className="pg-plan-kpis"><div><dt>{t('planner.totalCost')}</dt><dd>{format(active.node['Total Cost'])}</dd></div>
          <div><dt>{t('planner.estimatedRows')}</dt><dd>{format(active.node['Plan Rows'])}</dd></div>
          {active.node['Actual Rows'] != null && <div><dt>{t('planner.actual')}</dt><dd>{format(active.node['Actual Rows'])}</dd></div>}</dl>
        {sql && !matches.length && <p className="small text-secondary">{t('planner.unmapped')}</p>}
        <details className="small"><summary className="fw-semibold">{t('planner.nodeDetails')}</summary>
          <dl className="pg-plan-properties">{props.map(([k, val]) => <div key={k}><dt>{k}</dt><dd>
            {typeof val === 'object' ? JSON.stringify(val) : String(val)}</dd></div>)}</dl>
        </details>
        </div>
        </section>
        <section role="tabpanel" className="pg-plan-inspector-detail" hidden={sidebar !== 'decisions'}
          id={tabId + 'decisions-panel'} aria-labelledby={tabId + 'decisions'} tabIndex={0}>
          <DecisionTrace key={model.key} result={model.result} />
        </section>
        <div className="mt-auto flex-shrink-0 border-top p-2">
          <CopyButton key={model.key} className="btn btn-sm btn-outline-secondary w-100" text={exportJson} label={t('planner.copy')} />
        </div>
      </aside>
    </div>
  </DetailCard>;
}
