import { memo, useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Database, GitFork, Workflow } from 'lucide-react';

import type { PlanResult, TraceEvent } from './engine';

const cost = (n: number | undefined) => n == null ? '—' : n.toLocaleString(undefined, { maximumFractionDigits: 2 });
const pathName = (path?: string) => path?.replace(/([a-z])([A-Z])/g, '$1 $2') ?? '—';

function groupEvents(events: TraceEvent[]) {
  const names = new Map<number, string | null>();
  const groups = new Map<number, { relations: number[]; comparisons: TraceEvent[]; paths: TraceEvent[] }>();
  for (const event of events) {
    if (event.kind === 'relation' && event.number != null && event.name) {
      const previous = names.get(event.number);
      names.set(event.number, previous === undefined || previous === event.name ? event.name : null);
    }
    if (event.group == null || !event.relations) continue;
    let group = groups.get(event.group);
    if (!group) {
      group = { relations: event.relations, comparisons: [], paths: [] };
      groups.set(event.group, group);
    }
    if (event.kind === 'comparison') group.comparisons.push(event);
    else if (event.kind === 'path') group.paths.push(event);
  }
  const counts = new Map<string, number>();
  for (const name of names.values()) if (name) counts.set(name, 1 + (counts.get(name) ?? 0));
  const relationName = (id: number) => {
    const name = names.get(id);
    if (!name) return '#' + id;
    return (counts.get(name) ?? 0) > 1 ? name + ' (#' + id + ')' : name;
  };
  return { groups, relationName };
}

function Comparison({ event }: { event: TraceEvent }) {
  const { t } = useTranslation();
  return <div className="pg-plan-comparison">
    {event.partial && <span className="small text-secondary">{t('planner.partialPaths')}</span>}
    <table className="table table-sm small mb-0" aria-label={t('planner.pathComparison')}>
      <thead><tr><td /><th scope="col">{t('planner.retained')}</th><th scope="col">{t('planner.discarded')}</th></tr></thead>
      <tbody><tr><th scope="row">{t('planner.path')}</th>
        <td>{pathName(event.path)}{event.index && <code className="d-block">{event.index}</code>}</td>
        <td>{pathName(event.alternative)}{event.alternative_index && <code className="d-block">{event.alternative_index}</code>}</td></tr>
        {[
          [t('planner.startupCost'), event.startup_cost, event.alternative_startup_cost],
          [t('planner.totalCost'), event.total_cost, event.alternative_cost],
          [t('planner.estimatedRows'), event.rows, undefined],
          [t('planner.orderKeys'), event.order_keys, event.alternative_order_keys],
          [t('planner.outerRelations'), event.required_outer, event.alternative_required_outer],
        ].map(([label, a, b]) => <tr key={label}><th scope="row">{label}</th>
          <td>{cost(typeof a === 'number' ? a : undefined)}</td><td>{cost(typeof b === 'number' ? b : undefined)}</td></tr>)}
      </tbody>
    </table>
  </div>;
}

function Events({ events }: { events: TraceEvent[] }) {
  const { t } = useTranslation();
  return <ol className="pg-plan-events">{events.map((e, i) => <li key={i}>
    {e.kind === 'comparison' ? <>{pathName(e.path)} <span className="text-secondary">
      {t('planner.preferredOver', { path: pathName(e.alternative), cost: cost(e.alternative_cost) })}</span></>
      : e.kind === 'path' ? <>{pathName(e.path)} · {e.decision} · {cost(e.total_cost)}</>
      : e.kind === 'relation' ? <>{t('planner.catalogLookup')} · {e.name}</>
      : <>{e.function ?? t('planner.selectivity')} · {e.columns?.join(', ') ?? e.operator} {e.fraction != null && cost(e.fraction * 100) + '%'}</>}
    {e.kind === 'path' && e.rows != null && <span className="text-secondary"> · {t('planner.tableRows', { rows: cost(e.rows) })}</span>}
    {e.index && <code className="d-block">{e.index}</code>}
  </li>)}</ol>;
}

export const DecisionTrace = memo(function DecisionTrace({ result }: { result?: PlanResult | undefined }) {
  const { t } = useTranslation();
  const { groups, relationName } = useMemo(() => groupEvents(result?.trace ?? []), [result]);
  const [expanded, setExpanded] = useState<number[]>([]);
  const [showEvents, setShowEvents] = useState(false);
  if (!result || result.origin === 'observed') return <p className="small text-secondary m-0">{t('planner.observedTrace')}</p>;
  return <div className="small">
    {groups.size === 0 && <p className="text-secondary mb-3">{t('planner.noComparisons')}</p>}
    {Array.from(groups, ([id, group]) => {
      const joined = group.relations.length > 1;
      const upper = group.relations.length === 0;
      const Icon = upper ? Workflow : joined ? GitFork : Database;
      const label = upper ? t('planner.upperPaths') : joined ? t('planner.joinPaths') : t('planner.accessPaths');
      const subject = upper ? [...new Set(group.paths.map(e => pathName(e.path)))].join(', ')
        : group.relations.map(relationName).join(' ⋈ ');
      const open = expanded.includes(id);
      return <details key={id} className="pg-plan-decision-group" open={open}
        onToggle={e => { const next = e.currentTarget.open;
          setExpanded(ids => next === ids.includes(id) ? ids : next ? [...ids, id] : ids.filter(n => n !== id)); }}>
        <summary><Icon size={15} aria-hidden="true" /> <span className="fw-semibold">{label}</span>
          <span className="d-block font-mono text-secondary">{subject}</span></summary>
        {open && (group.comparisons.length ? group.comparisons.map((event, i) => <Comparison key={i} event={event} />)
          : <><p className="small text-secondary mt-2 mb-1">{t('planner.noCompetitor')}</p><Events events={group.paths} /></>)}
      </details>;
    })}
    <details className="mt-3" open={showEvents} onToggle={e => setShowEvents(e.currentTarget.open)}>
      <summary className="fw-semibold">{t('planner.chronological')} <span className="text-secondary fw-normal">
        {t('planner.events', { count: result.trace.length })}</span></summary>
      {showEvents && <Events events={result.trace} />}
    </details>
    {result.trace_truncated && <p className="text-secondary mt-2">{t('planner.traceLimit')}</p>}
  </div>;
});
