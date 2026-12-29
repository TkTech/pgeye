import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { LineChart, Line, ResponsiveContainer, XAxis, YAxis, Tooltip } from 'recharts';
import { rechartsTooltipProps } from '@/components/charts/tooltipStyle';
import { useDebounced } from '@/lib/useDebounced';
import { StatusBadge } from '@/components/common/StatusBadge';
import { PlannerWorker, resizeRows, snapshot, type SnapshotContext, type ExperimentRelation, type PlanResult } from './engine';
import { PlanChangeDetail } from './PlanProperty';
import { planChanges, type PlanChange } from './planChanges';
import { displaySetting, settingValue, numericSetting, pathPenaltySetting, type PlannerSetting, type Settings } from './settings';

interface Sample {
  value: string;
  label: string;
  cost?: number;
  changes?: PlanChange[];
  warnings?: string[];
  error?: string;
}

export type SensitivityAxis =
  | { kind: 'setting'; key: string; setting: PlannerSetting }
  | { kind: 'rows'; table: ExperimentRelation; rows: number; scaleFrom: ExperimentRelation | undefined };

export interface SensitivityProps {
  version: number; context: SnapshotContext; request: object; relations: ExperimentRelation[]; settings: Settings;
  knownReference: PlanResult | undefined; onTryPlan: (result: PlanResult, tables: ExperimentRelation[], setting?: Settings) => void;
}

function rowTrials(rows: number) {
  if (rows === 0) return ['0', '100', '1000', '10000'];
  return [0.1, 0.5, 1, 2, 10].map(factor => String(Math.max(1, Math.round(rows * factor))));
}

export function Sensitivity({ axis, ...props }: SensitivityProps & { axis: SensitivityAxis }) {
  const { t } = useTranslation();
  const [edited, setEdited] = useState<string>();
  const settled = useDebounced(edited);
  const key = axis.kind === 'setting' ? axis.key : 'rows';
  const current = axis.kind === 'rows' ? String(axis.rows) : settingValue(props.version, key, props.settings, axis.setting.initial, props.context);
  const defaults = axis.kind === 'rows' ? rowTrials(axis.rows) : axis.setting.trials;
  const suggested = current && !defaults.includes(current) ? [current, ...defaults] : defaults;
  const input = edited ?? [...new Set(suggested)].join('\n');
  const values = useMemo(() => [...new Set(input.split('\n').map(value => displaySetting(props.version, key, value.trim())).filter(Boolean))], [key, input, props.version]);

  return <div className="p-3">
    <details className="small mt-2">
      <summary className="text-secondary">{t('lab.trialValues')}</summary>
      <label htmlFor="sensitivity-values" className="d-block mt-2">{t('lab.onePerLine')}
        <textarea id="sensitivity-values" className="form-control form-control-sm font-mono mt-1" rows={Math.min(6, Math.max(2, values.length))}
          spellCheck={false} value={input} onChange={e => setEdited(e.target.value)} />
      </label>
    </details>
    {values.length < 2 ? <p className="form-text mb-0">{t('lab.twoValues')}</p>
      : (edited === undefined || edited === settled) &&
        <ComparisonResults key={input} {...props} axis={axis} current={current} values={values} />}
  </div>;
}

function ComparisonResults({ version, context, request, relations, settings, axis: input, current, values, knownReference, onTryPlan }:
  SensitivityProps & { axis: SensitivityAxis; current: string | undefined; values: string[] }) {
  const { t } = useTranslation();
  const axis = input.kind === 'setting' ? input.key : 'rows';
  const table = input.kind === 'rows' ? input.table : undefined;
  const [samples, setSamples] = useState<Sample[]>([]);
  const [canceled, setCanceled] = useState(false);
  const worker = useRef<PlannerWorker | undefined>(undefined);
  const busy = !canceled && samples.length < values.length;
  const costScale = axis.endsWith('_cost');
  const chartData = samples.filter(p => p.cost !== undefined).map(p => ({ ...p, x: numericSetting(version, axis, p.value) }));
  const numericAxis = chartData.every(p => p.x !== undefined);
  if (numericAxis) chartData.sort((a, b) => a.x! - b.x!);
  const ticks = chartData.flatMap(p => p.x === undefined ? [] : [p.x]);
  const logScale = ticks.length > 1 && ticks[0]! > 0 && ticks.at(-1)! / ticks[0]! >= 100;
  const axisLabel = (x: number) => chartData.find(p => p.x === x)?.label ?? String(x);

  const penalty = pathPenaltySetting(axis, version);
  const [reference, setReference] = useState<PlanResult | undefined>(knownReference);
  const [referenceError, setReferenceError] = useState('');
  const [trialError, setTrialError] = useState('');
  const [pendingTrial, setPendingTrial] = useState('');
  const trialWorker = useRef<PlannerWorker | undefined>(undefined);
  useEffect(() => () => { trialWorker.current?.stop(); trialWorker.current = undefined; }, []);

  const trialInputs = useCallback((value?: string): { tables: ExperimentRelation[]; setting?: Settings } => {
    if (value === undefined || value === current) return { tables: relations };
    if (input.kind === 'setting') return { tables: relations, setting: { [input.key]: value } };
    if (!/^\d+$/.test(value) || !Number.isSafeInteger(Number(value))) throw new Error(t('lab.invalidRows'));
    return { tables: relations.map(r => r === input.table ? resizeRows(r, Number(value), input.scaleFrom) : r) };
  }, [current, input, relations, t]);

  const buildRequest = useCallback(({ tables, setting }: ReturnType<typeof trialInputs>, trace = false) => ({
    ...request, trace, snapshot: snapshot(tables, { ...settings, ...setting }, context),
  }), [context, request, settings]);

  async function tryPlan(value: string) {
    const planner = new PlannerWorker();
    trialWorker.current?.stop();
    trialWorker.current = planner;
    setPendingTrial(value); setTrialError('');
    try {
      const inputs = trialInputs(value);
      const plan = await planner.request<PlanResult>(version, buildRequest(inputs, true));
      if (trialWorker.current === planner) onTryPlan(plan, inputs.tables, inputs.setting);
    } catch (error) {
      if (trialWorker.current === planner) setTrialError(error instanceof Error ? error.message : String(error));
    } finally {
      planner.stop();
      if (trialWorker.current === planner) { trialWorker.current = undefined; setPendingTrial(''); }
    }
  }

  useEffect(() => {
    const planner = new PlannerWorker();
    worker.current = planner;
    async function compare() {
      let control = knownReference;
      if (!control) {
        try {
          control = await planner.request<PlanResult>(version, buildRequest(trialInputs()));
          if (worker.current === planner) setReference(control);
        } catch (e) {
          if (worker.current === planner) setReferenceError(e instanceof Error ? e.message : String(e));
        }
      }
      const completed: Sample[] = [];
      for (const value of values) {
        if (worker.current !== planner) return;
        const label = table && /^\d+$/.test(value) ? Number(value).toLocaleString() : value;
        let sample: Sample;
        try {
          const result = value === current && control ? control : await planner.request<PlanResult>(version, buildRequest(trialInputs(value)));
          const plan = result.explain[0]!.Plan;
          const cost = plan['Total Cost'];
          if (cost == null) throw new Error(t('lab.noCost'));
          sample = { value, label, cost, warnings: result.warnings.filter(w => !control?.warnings.includes(w)) };
          if (control) sample.changes = planChanges(control.explain[0]!.Plan, plan);
        } catch (e) { sample = { value, label, error: e instanceof Error ? e.message : String(e) }; }
        if (worker.current !== planner) return;
        completed.push(sample);
        setSamples([...completed]);
      }
    }
    void compare().finally(() => planner.stop());
    return () => { worker.current = undefined; planner.stop(); };
  }, [buildRequest, current, knownReference, t, table, trialInputs, values, version]);

  return <>
    {busy && <div className="d-flex align-items-center gap-2 mt-2">
      <small className="text-secondary" role="status">{t('planner.replanning')}</small>
      <button className="btn btn-outline-secondary btn-sm" onClick={() => {
        worker.current?.stop(); worker.current = undefined; setCanceled(true);
      }}>{t('common.cancel')}</button>
    </div>}
    {referenceError && <div className="alert alert-warning py-2 mt-2">{t('lab.referenceError', { reason: referenceError })}</div>}
    {trialError && <div role="alert" className="alert alert-danger py-2 mt-2">{trialError}</div>}
    {canceled && <p className="form-text">{t('lab.trialsCanceled', { done: samples.length, total: values.length })}</p>}
    {samples.length > 0 && <>
      {reference && <p className="small text-secondary mt-3 mb-1">{t('lab.currentEstimate', {
        value: current ?? t('lab.unknownSessionValue'), cost: reference.explain[0]!.Plan['Total Cost']?.toLocaleString() ?? '—' })}</p>}
      {penalty && <p className="small text-secondary">{t('lab.penaltyHint')}</p>}
      {costScale && <p className="small text-secondary mt-3">{t('lab.costScaleHint')}</p>}
      {!costScale && !penalty && chartData.length > 1 &&
        <div className="mt-3 small" aria-hidden="true"><ResponsiveContainer width="100%" height={165}>
          <LineChart data={chartData} margin={{ top: 10, right: 25, bottom: 4, left: 8 }}>
            {numericAxis ? <XAxis stroke="var(--pg-chart-axis)" dataKey="x" type="number" scale={logScale ? 'log' : 'linear'}
              domain={['dataMin', 'dataMax']} ticks={ticks} tickFormatter={axisLabel} />
              : <XAxis stroke="var(--pg-chart-axis)" dataKey="label" />}
            <YAxis stroke="var(--pg-chart-axis)" width={65} tickFormatter={(v: number) => Intl.NumberFormat(undefined, { notation: 'compact' }).format(v)} />
            <Tooltip {...rechartsTooltipProps} labelFormatter={value => numericAxis ? axisLabel(Number(value)) : String(value)}
              cursor={{ stroke: 'var(--pg-chart-axis)', strokeDasharray: '3 3' }} />
            <Line dataKey="cost" name={t('planner.totalCost')} stroke="var(--pg-chart-c1)" strokeWidth={2}
              dot={{ fill: 'var(--pg-bg)' }} activeDot={{ stroke: 'var(--pg-bg)' }} isAnimationActive={false} />
          </LineChart></ResponsiveContainer></div>}
      <div className="table-responsive mt-2"><table className="table table-sm small mb-0" aria-label={t('lab.sensitivity')}>
        <thead><tr>{[table ? t('planner.rows') : axis, t('planner.totalCost'), t('lab.planDifferences'), t('lab.scenarioInput')].map(h => <th scope="col" key={h}>{h}</th>)}</tr></thead>
        <tbody>{samples.map(p => <tr key={p.value}><th scope="row">{p.label} {p.value === current && <StatusBadge>{t('lab.current')}</StatusBadge>}</th>
          {p.error !== undefined ? <td colSpan={3} className="text-danger">{p.error}</td> : <>
            <td>{p.cost?.toLocaleString()}</td>
            <td className="text-break">{p.changes?.length ? <>
              <StatusBadge tone="info">{t('lab.planChanged')}</StatusBadge>
              <div><PlanChangeDetail change={p.changes[0]!} /></div>
              {p.changes.length > 1 && <details><summary>{t('lab.moreChanges', { count: p.changes.length - 1 })}</summary>
                {p.changes.slice(1).map((change, i) => <div key={i}><PlanChangeDetail change={change} /></div>)}</details>}
            </> : p.changes ? t('lab.sameOperations') : '—'}
              {!!p.warnings?.length && <details><summary>{t('planner.assumptions', { count: p.warnings.length })}</summary>
                {p.warnings.map(w => <div key={w}>{w}</div>)}</details>}
            </td>
            <td><button type="button" className="btn btn-sm btn-outline-secondary" disabled={!!pendingTrial} onClick={() => void tryPlan(p.value)}>
              {pendingTrial === p.value ? t('planner.replanning') : t('lab.tryPlan')}</button></td>
          </>}
        </tr>)}</tbody>
      </table></div>
    </>}
  </>;
}
