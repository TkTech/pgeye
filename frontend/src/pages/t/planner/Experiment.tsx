import { useEffect, useEffectEvent, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { CheckCircle2, Lightbulb, Play, Plus } from 'lucide-react';

import { Spinner } from '@/components/common/Spinner';
import { TabbedPanel } from '@/components/common/TabbedPanel';
import { FormMessage } from '@/components/common/FormMessage';
import { PageHeader } from '@/components/common/PageHeader';
import { StatusBadge } from '@/components/common/StatusBadge';
import type { PlannerDatabase } from '@/lib/generated/models';
import { PlanExplorer } from './PlanExplorer';
import { SqlEditor } from './SqlEditor';
import { PlannerWorker, applyPrelude, indexSizeKeys, materializedRelations, scenarioSnapshot, snapshot, type LabCatalog, type ExperimentIndex, type ExperimentRelation, type PlanResult, type Reference, type SourceSpan } from './engine';

import type { IndexSize } from './IndexDesigner';
import { RelationEdits } from './relationEdits';
import { plannerSettings, plannerVersions as versions, type Settings } from './settings';
import { IndexSuggestion } from './IndexSuggestion';
import { VariationHistory } from './VariationHistory';
import { BASELINE, OBSERVED, noOverrides, sameInputs, describeEdits, type Inputs, type Variation } from './variations';
import { useModal } from '@/contexts/ModalStackContext';
import { VariationDialog } from './VariationDialog';

type LabTab = 'input' | 'plan';

interface Baseline {
  plan: PlanResult;
  sourceSql: string;
  catalog: LabCatalog;
  replayError?: string;
  request: Record<string, unknown>;
}

export interface AdvisorExperiment {
  version: number;
  base: Baseline;
  relations: ExperimentRelation[];
  scenario: PlanResult;
}

interface TargetCatalog {
  targetId: string;
  db: string;
  databases: PlannerDatabase[];
  onDatabase: (db: string) => void;
  loadCatalog: (refs: Reference[], searchPath: string, signal: AbortSignal) => Promise<LabCatalog>;
}

export function Experiment({ target, major, initial, statementSql, initialPrelude = '', autoPlan = false }: {
  target?: TargetCatalog;
  major?: number; initial?: AdvisorExperiment | undefined; statementSql?: string | undefined; initialPrelude?: string; autoPlan?: boolean;
}) {
  const db = target?.db ?? '';
  const targetId = target?.targetId ?? '';
  const { t } = useTranslation();
  const [versionEdit, setVersion] = useState<number | undefined>(initial?.version);
  const version = versionEdit ?? (major || versions[0]!);
  const supportedSettings = plannerSettings(version);
  const [planOnMount] = useState(() => autoPlan && versions.includes(version) && !initial);
  const [tab, setTab] = useState<LabTab>(initial || planOnMount ? 'plan' : 'input');
  const historyPanel = useRef<HTMLDetailsElement>(null);
  const planTab = useRef<HTMLButtonElement>(null);
  const [kind, setKind] = useState<'sql' | 'explain'>('sql');
  const [sqlEdit, setSql] = useState<string | undefined>(initial?.base.sourceSql);
  const [observed, setObserved] = useState('');
  const [matchingSql, setMatchingSql] = useState<string>();
  const embeddedSql = useMemo(() => {
    try {
      const parsed: unknown = JSON.parse(observed);
      const doc: unknown = Array.isArray(parsed) ? parsed[0] : parsed;
      if (!doc || typeof doc !== 'object' || !('Query Text' in doc)) return undefined;
      const query = doc['Query Text'];
      return typeof query === 'string' ? query : undefined;
    } catch { return undefined; }
  }, [observed]);
  const inputSql = sqlEdit ?? statementSql ?? '';
  const replaySql = matchingSql ?? embeddedSql ?? '';
  const sql = kind === 'explain' ? replaySql : inputSql;
  const [mode, setMode] = useState<'generic' | 'custom'>('generic');
  const [types, setTypes] = useState('');
  const [bindings, setBindings] = useState('');
  const [intervalStyle, setIntervalStyle] = useState('');
  const [dateStyle, setDateStyle] = useState('');
  const sessionPanel = useRef<HTMLDetailsElement>(null);
  const [sessionZone, setSessionZone] = useState('');
  const [abbreviations, setAbbreviations] = useState('');
  const [sessionPath, setSessionPath] = useState('');
  const [prelude, setPrelude] = useState(initialPrelude);
  const [overrides, setOverrides] = useState<Settings>({});
  const [edits] = useState(() => new RelationEdits());
  const panel = useRef<HTMLDivElement>(null);
  const startingInputs = useRef<Inputs>(undefined);
  const variationModal = useModal();
  const [bindingError, setBindingError] = useState('');
  const preludePanel = useRef<HTMLDetailsElement>(null);
  const bindingInput = useRef<HTMLInputElement>(null);
  const [base, setBase] = useState<Baseline | undefined>(initial?.base);
  const [relations, setRelations] = useState<ExperimentRelation[]>(initial?.relations ?? []);
  const [history, setHistory] = useState<Variation[]>(() => initial ? [{
    id: 1, parent: BASELINE, title: t('lab.recommendedChange'), document: initial.scenario.explain[0]!, result: initial.scenario,
    relations: initial.relations, overrides: noOverrides,
  }] : []);
  const nextId = useRef(initial ? 2 : 1);
  const [selected, setSelected] = useState(initial ? 1 : BASELINE);
  const [announcement, setAnnouncement] = useState('');
  function resetHistory() {
    nextId.current = 1; setHistory([]); setSelected(BASELINE); setAnnouncement('');
  }
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');
  const [worker] = useState(() => new PlannerWorker());
  const token = useRef(0);
  const controller = useRef<AbortController>(undefined);
  useEffect(() => () => { token.current++; controller.current?.abort(); worker.stop(); }, [worker]);

  function invalidate() {
    setTab('input');
    if (base) edits.remember(base.catalog.relations, relations);
    resetHistory();
    token.current++;
    controller.current?.abort();
    if (busy) worker.stop();
    setBindingError('');
    setBusy(''); setError(''); setBase(undefined); setRelations([]);
  }
  function showBindingError(message: string) {
    setBindingError(message);
    bindingInput.current?.focus();
  }
  function updateRelations(next: ExperimentRelation[]) {
    setError(''); setRelations(next);
  }
  function updateSettings(next: Settings) {
    setOverrides(next); setError('');
  }
  async function checkIndex(relation: ExperimentRelation, definition: string | null, size: IndexSize, original?: ExperimentIndex) {
    const id = ++token.current;
    setBusy(t('planner.checkingIndex'));
    try {
      let index: ExperimentIndex | undefined;
      if (definition !== null) {
        const def = await worker.request<{ name: string; schema: string; table: string }>(version, { describe_index: definition });
        if (def.schema !== relation.schema || def.table !== relation.name) throw new Error(t('planner.wrongTable'));
        index = {
          ...original, ...size, name: def.name, definition,
          columns: original?.definition === definition ? original.columns : [],
        };
        for (const key of indexSizeKeys)
          if (size[key] == null) delete index[key];
      }
      const updated = relations.map(r => {
        if (r !== relation) return r;
        const indexes = r.indexes.filter(i => i !== original);
        if (index) indexes.push(index);
        return { ...r, indexes };
      });
      const proposed = await scenarioSnapshot(worker, version, relations, updated, settings, base?.catalog.context);
      // Size and constraint edits can change the snapshot after DDL validation.
      await worker.request(version, { apply: '', snapshot: proposed });
      if (token.current !== id) throw new DOMException('Planning canceled', 'AbortError');
      updateRelations(materializedRelations(proposed.relations ?? [], updated));
    } finally {
      if (token.current === id) setBusy('');
    }
  }
  async function buildBaseline(onMount = false) {
    const id = ++token.current;
    controller.current = new AbortController();
    setError('');
    try {
      if (base) edits.remember(base.catalog.relations, relations);
      setBusy(t('planner.preparing'));
      const asOf = Date.now();
      const query = sql.trim();
      const imported = kind === 'explain' ? observed.trim() : '';
      let parameterTypes: unknown = [];
      if (query && types.trim()) {
        try { parameterTypes = JSON.parse(types); } catch { throw new Error(t('lab.invalidTypes')); }
        if (!Array.isArray(parameterTypes) || !parameterTypes.every(type => typeof type === 'string'))
          throw new Error(t('lab.invalidTypes'));
      }
      const request: Record<string, unknown> = {
        sql: query, mode, ...(imported && { explain: imported }),
        parameter_types: parameterTypes,
      };
      if (mode === 'custom' && query) {
        const input = bindings.trim() || '[]';
        let values: unknown;
        try { values = JSON.parse(input); }
        catch { /* Invalid JSON and invalid array elements use the same field guidance. */ }
        if (!Array.isArray(values) || !values.every(v => v === null || ['number', 'string', 'boolean'].includes(typeof v))) {
          showBindingError(t('planner.invalidValues'));
          return;
        }
        // This is a validated, flat array. Send numeric tokens as PostgreSQL text
        // bindings so the JS number representation never changes a digit.
        const tokens = input.match(/"(?:\\.|[^"\\])*"|[^,\s[\]]+/g) ?? [];
        request.parameters = values.map((value: unknown, i) => typeof value === 'number' ? tokens[i] : value);
      }
      const importedPlan = imported ? await worker.request<PlanResult>(version, { explain: imported }) : undefined;
      const sourceSql = query || importedPlan?.explain[0]?.['Query Text'] || '';
      let catalog: LabCatalog = { context: { version, as_of_unix_ms: asOf }, relations: [], settings: {}, warnings: [] };
      let plan = importedPlan;
      let replayError: string | undefined;
      try {
        if (query) {
          const importedPath = importedPlan?.explain[0]?.Settings?.search_path;
          const searchPath = sessionPath.trim() || (typeof importedPath === 'string' ? importedPath : '');
          if (target) {
            const refs = await worker.request<Reference[]>(version, { sql: query, references_only: true });
            if (token.current !== id) return;
            setBusy(t('planner.loadingCatalog'));
            catalog = await target.loadCatalog(refs, searchPath, controller.current.signal);
            catalog.context = { ...catalog.context, version, as_of_unix_ms: asOf };
          }
          const effective = { ...catalog.settings };
          const omitted: string[] = [];
          for (const [key, value] of Object.entries(importedPlan?.explain[0]?.Settings ?? {})) {
            if (Object.hasOwn(supportedSettings, key) && ['number', 'boolean', 'string'].includes(typeof value))
              effective[key] = String(value);
            else omitted.push(key);
          }
          for (const key of Object.keys(effective)) {
            if (!Object.hasOwn(supportedSettings, key)) { omitted.push(key); delete effective[key]; }
          }
          if (intervalStyle) effective.IntervalStyle = intervalStyle;
          if (dateStyle) effective.DateStyle = dateStyle;
          if (sessionZone.trim()) effective.TimeZone = sessionZone.trim();
          if (abbreviations) effective.timezone_abbreviations = abbreviations;
          if (searchPath) effective.search_path = searchPath;
          catalog = { ...catalog, settings: effective, warnings: [...catalog.warnings] };
          if (omitted.length) catalog.warnings.push(t('lab.unavailableSettings', { version, keys: [...new Set(omitted)].join(', ') }));
          if (prelude.trim()) {
            catalog = { ...catalog, relations: await applyPrelude(worker, version, prelude, catalog) };
          }
          if (token.current !== id) return;
          setBusy(t('planner.building'));
          plan = await worker.request<PlanResult>(version, { ...request, snapshot: snapshot(catalog.relations, catalog.settings, catalog.context) });
        }
      } catch (err) {
        let reason = err instanceof Error ? err.message : String(err);
        if (reason.includes("executing session's") && sessionPanel.current) sessionPanel.current.open = true;
        if (/^relation .* does not exist/.test(reason)) {
          if (!target && preludePanel.current) preludePanel.current.open = true;
          reason = target ? t('lab.missingCatalog', { reason, db }) : t('lab.missingPrelude', { reason });
        }
        if (!plan) throw new Error(reason, { cause: err });
        replayError = t('planner.replayFailed', { reason });
      }
      if (!plan || token.current !== id) return;
      if (plan.origin === 'observed' && sourceSql) {
        try { plan.source_spans = await worker.request<SourceSpan[]>(version, { sql: sourceSql, source_only: true }); }
        catch { catalog.warnings.push(t('planner.sourceUnavailable')); }
      }
      if (token.current !== id) return;
      setBase({ plan, catalog, request, sourceSql, ...(replayError && { replayError }) });
      if (catalog.context.search_path && overrides.search_path !== undefined) {
        const next = { ...overrides };
        delete next.search_path;
        setOverrides(next);
      }
      resetHistory();
      setRelations(edits.restore(catalog.relations));
      if (!onMount) showExplorer();
    } catch (err) {
      if (token.current !== id) return;
      setTab('input');
      const message = err instanceof Error ? err.message : String(err);
      const count = mode === 'custom' && /^expected (\d+) parameter values$/.exec(message);
      if (count) showBindingError(t('planner.valueCount', { count: Number(count[1]) }));
      else setError(message);
    } finally {
      if (token.current === id) setBusy('');
    }
  }
  const buildLinkedQuery = useEffectEvent(() => { void buildBaseline(true); });
  useEffect(() => {
    if (!planOnMount) return;
    let canceled = false;
    queueMicrotask(() => { if (!canceled) buildLinkedQuery(); });
    return () => { canceled = true; };
  }, [planOnMount]);
  const settings = useMemo(() => ({ ...base?.catalog.settings, ...overrides }), [base, overrides]);
  const root = base?.plan.explain[0]?.Plan;
  const observedPlan = base?.plan.observed?.[0];
  const simulated = base?.plan.origin === 'simulated';
  const capture = target?.databases.find(item => item.database === db);
  const baseline: Variation | undefined = base && root ? { id: BASELINE, title: simulated ? t('planner.baseline') : t('planner.observed'),
    document: base.plan.explain[0]!, result: base.plan, relations: base.catalog.relations, overrides: noOverrides } : undefined;
  const observedEntry = baseline && observedPlan ? { ...baseline, id: OBSERVED, title: t('planner.observed'), document: observedPlan, result: undefined } : undefined;
  const entries = [...history].reverse().concat(baseline ? [baseline] : [], observedEntry ? [observedEntry] : []);
  const active = entries.find(item => item.id === selected);
  const inputs = { relations, overrides };
  const dirty = !!active && !sameInputs(inputs, active);
  const differsFromBaseline = !!baseline && !sameInputs(inputs, baseline);
  const warnings = [...new Set([...(base?.catalog.warnings ?? []), ...base?.plan.warnings ?? [], ...active?.result?.warnings ?? []])];

  async function runScenario() {
    if (!base || !active) return;
    const id = ++token.current;
    setBusy(t('planner.replanning')); setError('');
    try {
      const plan = await worker.request<PlanResult>(version, { ...base.request, snapshot: snapshot(relations, settings, base.catalog.context) });
      if (token.current === id) addVariation(describeEdits(active, inputs, t), plan, inputs);
    } catch (err) {
      if (token.current === id) setError(err instanceof Error ? err.message : String(err));
    } finally {
      if (token.current === id) setBusy('');
    }
  }
  function selectVariation(entry: Variation) {
    setSelected(entry.id); setOverrides(entry.overrides); updateRelations(entry.relations);
    setAnnouncement('');
  }
  function showExplorer() {
    setTab('plan');
    requestAnimationFrame(() => {
      planTab.current?.focus({ preventScroll: true });
      if (panel.current && panel.current.getBoundingClientRect().top < 0)
        panel.current.scrollIntoView({ block: 'start' });
    });
  }
  function addVariation(title: string, plan: PlanResult, values: Inputs, recommendation?: string) {
    const id = nextId.current++;
    const entry: Variation = { id, title, parent: selected === OBSERVED ? BASELINE : selected, document: plan.explain[0]!, result: plan, ...values, ...(recommendation && { recommendation }) };
    startingInputs.current = undefined;
    variationModal.close();
    setHistory(previous => [...previous, entry]); selectVariation(entry);
    setAnnouncement(t('lab.variationAdded', { number: id, title }));
    if (historyPanel.current) historyPanel.current.open = true;
    showExplorer();
  }

  const inputContent = (
    <form className="p-3" onSubmit={e => { e.preventDefault(); void buildBaseline(); }}>
      <div className="row g-3 mb-3">
        {target && <label className="col-sm-5 small fw-semibold">{t('planner.database')}
          <select aria-label={t('planner.database')} className="form-select form-select-sm mt-1" value={db} onChange={e => { invalidate(); edits.clear(); setOverrides({}); target.onDatabase(e.target.value); }}>
            {!db && <option value="">{t('lab.noCatalog')}</option>}
            {[...new Set([db, ...target.databases.map(d => d.database)])].filter(Boolean).map(d => <option key={d}>{d}</option>)}
          </select>
          {capture && <small className="form-text">{t('lab.latestCatalog', { time: new Date(capture.schema_sampled_at).toLocaleString() })}</small>}
        </label>}
        <label className="col-sm small fw-semibold">{t('planner.engine')}
          <select aria-label={t('planner.engine')} className="form-select form-select-sm mt-1" value={version} onChange={e => {
            const next = Number(e.target.value);
            const supported = plannerSettings(next);
            invalidate();
            setOverrides(previous => Object.fromEntries(Object.entries(previous).filter(([key]) => Object.hasOwn(supported, key))));
            setVersion(next);
          }}>
            {!versions.includes(version) && <option value={version}>{t('planner.unsupported', { version })}</option>}
            {versions.map(v => <option key={v} value={v}>{t('planner.engineVersion', { version: v })}{v === major ? ' · ' + t('planner.target') : ''}</option>)}
          </select>
        </label>
        <label className="col-sm-4 small fw-semibold">{t('planner.mode')}
          <select aria-label={t('planner.mode')} className="form-select form-select-sm mt-1" value={mode} onChange={e => { invalidate(); setMode(e.target.value === 'custom' ? 'custom' : 'generic'); }}>
            <option value="generic">{t('planner.generic')}</option><option value="custom">{t('planner.custom')}</option>
          </select>
        </label>
      </div>
      <div className="btn-group btn-group-sm mb-2">
        {(['sql', 'explain'] as const).map(k => <button key={k} type="button" aria-pressed={kind === k}
          className={'btn btn-outline-secondary' + (k === kind ? ' active' : '')}
          onClick={() => { if (k !== kind) { invalidate(); setKind(k); } }}>
          {k === 'sql' ? t('planner.sql') : t('planner.explain')}
        </button>)}
      </div>
      {kind === 'explain' && <label className="small fw-semibold d-block mb-3">{t('planner.observed')}
        <textarea aria-label={t('planner.observed')} className="form-control font-mono mt-1" rows={5} spellCheck={false}
          value={observed} placeholder={t('planner.explainPlaceholder')} onChange={e => { invalidate(); edits.clear(); setOverrides({}); setObserved(e.target.value); setMatchingSql(undefined); }} />
      </label>}
      <div>
        {kind === 'explain' && <div className="small fw-semibold">{t('planner.matchingSql')}</div>}
        <SqlEditor value={sql} target={targetId} database={db} onChange={value => { invalidate(); if (kind === 'explain') setMatchingSql(value); else setSql(value); }} />
        {targetId && <small className="text-secondary">{t('planner.completionHint')}</small>}
      </div>
      <details ref={preludePanel} className="small mt-2">
        <summary className="text-secondary">{t('lab.prelude')}</summary>
        <SqlEditor target="" database="" label={t('lab.prelude')} value={prelude} onChange={v => { invalidate(); setPrelude(v); }} />
      </details>
      {sql && <details className="small mt-2" open={mode === 'custom' || undefined}>
        <summary className="text-secondary">{t('planner.parameters')}</summary>
        <div className="row g-2 my-1">
          <label className="col-sm small">{t('planner.types')}
            <input aria-label={t('planner.types')} className="form-control form-control-sm font-mono" placeholder={t('planner.inferTypes')} value={types} onChange={e => { invalidate(); setTypes(e.target.value); }} />
          </label>
          {mode === 'custom' && <label className="col-sm small">{t('planner.values')}
            <input ref={bindingInput} aria-label={t('planner.values')} aria-describedby="planner-values-help"
              aria-invalid={!!bindingError} className={'form-control form-control-sm font-mono' + (bindingError ? ' is-invalid' : '')}
              value={bindings} onChange={e => { invalidate(); setBindings(e.target.value); }} />
            <small id="planner-values-help" className={bindingError ? 'invalid-feedback' : 'form-text'}>{bindingError || t('planner.valuesHint')}</small>
          </label>}
        </div>
      </details>}
      {sql.trim() && <details ref={sessionPanel} className="mt-2">
        <summary className="small fw-semibold">{t('lab.sessionSettings')}</summary>
        <div className="row g-2 mt-1">
          <label className="col-sm small fw-semibold">{t('lab.sessionTimeZone')}
            <input aria-label={t('lab.sessionTimeZone')} className="form-control form-control-sm mt-1" value={sessionZone} placeholder="America/New_York"
              onChange={e => { invalidate(); setSessionZone(e.target.value); }} />
          </label>
          <label className="col-sm small fw-semibold">{t('lab.sessionDateStyle')}
            <input aria-label={t('lab.sessionDateStyle')} className="form-control form-control-sm mt-1" list="planner-date-styles" value={dateStyle} placeholder={t('lab.noOverride')}
              onChange={e => { invalidate(); setDateStyle(e.target.value); }} />
            <datalist id="planner-date-styles">
              {supportedSettings.DateStyle?.trials.map(style => <option key={style} value={style} />)}
            </datalist>
          </label>
          {supportedSettings.IntervalStyle && <label className="col-sm small fw-semibold">{t('lab.sessionIntervalStyle')}
            <select aria-label={t('lab.sessionIntervalStyle')} className="form-select form-select-sm mt-1" value={intervalStyle}
              onChange={e => { invalidate(); setIntervalStyle(e.target.value); }}>
              <option value="">{t('lab.noOverride')}</option>
              {supportedSettings.IntervalStyle.trials.map(style => <option key={style}>{style}</option>)}
            </select>
          </label>}
          {supportedSettings.timezone_abbreviations && <label className="col-sm small fw-semibold">{t('lab.sessionAbbreviations')}
            <select aria-label={t('lab.sessionAbbreviations')} className="form-select form-select-sm mt-1" value={abbreviations}
              onChange={e => { invalidate(); setAbbreviations(e.target.value); }}>
              <option value="">{t('lab.noOverride')}</option>
              {supportedSettings.timezone_abbreviations.trials.map(name => <option key={name}>{name}</option>)}
            </select>
          </label>}
          <label className="col-sm small fw-semibold">{t('lab.sessionSearchPath')}
            <input aria-label={t('lab.sessionSearchPath')} className="form-control form-control-sm mt-1" value={sessionPath} placeholder="public"
              onChange={e => { invalidate(); setSessionPath(e.target.value); }} />
          </label>
        </div>
      </details>}
      <div className="d-flex flex-wrap align-items-center gap-3 mt-3">
        <button type="submit" className="btn btn-primary btn-sm" disabled={!!busy || !versions.includes(version) || !(kind === 'sql' ? sql.trim() : observed.trim())}>
          <Play size={14} aria-hidden="true" /> {kind === 'explain' && !sql.trim() ? t('planner.inspect') : t('planner.build')}
        </button>
        <small className="text-secondary" role="status">{busy || (targetId ? t('planner.local') : t('lab.local'))}</small>
      </div>
    </form>
  );
  const planContent = base ? <>
    {base.replayError && <FormMessage msg={{ kind: 'err', text: base.replayError }} />}
    {active && <PlanExplorer sql={base.sourceSql} spans={base.plan.source_spans}
      actions={base.plan.version && <StatusBadge>{t('planner.engineVersion', { version: base.plan.version })}</StatusBadge>}
      model={active} baseline={base.plan.explain[0]!} />}
    {!simulated && !base.replayError && <p className="text-secondary small m-3">{t('planner.observedHint')}</p>}
    {warnings.length > 0 && <details className="border-top"><summary className="p-3 small fw-semibold">{t('planner.assumptions', { count: warnings.length })}</summary>
      <ul className="small my-3 pe-3">{warnings.map(w => <li key={w}>{w}</li>)}</ul></details>}
  </> : tab === 'plan' && <Spinner label={busy || t('planner.preparing')} />;
  function cancelVariation() {
    if (!startingInputs.current) return;
    if (busy) { token.current++; worker.stop(); setBusy(''); }
    updateRelations(startingInputs.current.relations);
    updateSettings(startingInputs.current.overrides);
    startingInputs.current = undefined;
    variationModal.close();
  }

  return <>
    <PageHeader title={<span className="d-inline-flex align-items-center gap-2">
      {t('planner.title')} <span className="d-inline-flex fs-6"><StatusBadge tone="info">{t('common.beta')}</StatusBadge></span>
    </span>} />
    <div className="alert alert-info py-2 px-3 small">{t('lab.betaNotice')}</div>
    <div className="pg-lab-container"><div className="pg-lab-layout">
      <div ref={panel} className="pg-lab-panel-column">
        {error && !variationModal.isOpen && <FormMessage className="mb-2" msg={{ kind: 'err', text: error }} />}
        <TabbedPanel<LabTab> label={t('planner.title')} active={tab} onSelect={setTab} tabs={[
          { id: 'input', label: t('planner.input'), content: inputContent },
          { id: 'plan', label: t('lab.planTab'), buttonRef: planTab, disabled: !base && tab !== 'plan', content: planContent },
        ]} />
      </div>
      <aside className="pg-lab-rail" aria-label={t('lab.experimentSidebar')}>
        <details open className="card pg-lab-panel">
          <summary className="card-header"><Lightbulb size={16} aria-hidden="true" /><span>{t('lab.suggestions')}</span></summary>
          {!simulated ? <p className="small text-secondary m-0 p-3">{t('lab.buildForSuggestions')}</p>
          : dirty ? <p className="small text-secondary m-0 p-3">{t('lab.runForSuggestions')}</p>
          : base && active?.result?.origin === 'simulated' ? <IndexSuggestion key={base.catalog.context.as_of_unix_ms + '-' + active.id} plan={active.result}
            context={base.catalog.context} relations={active.relations} settings={base.catalog.settings} overrides={active.overrides} request={base.request} version={version} disabled={!!busy}
            accepted={history.flatMap(h => h.parent === selected && h.recommendation ? [h.recommendation] : [])}
            apply={r => addVariation(r.title, r.plan, { relations: r.relations, overrides: active.overrides }, r.definition)} />
          : <p className="small text-secondary m-0 p-3">{t('lab.observedSuggestions')}</p>}
        </details>
        <div className="d-grid gap-2">
          <button type="button" className="btn btn-primary btn-sm" aria-haspopup="dialog" disabled={!simulated || !!busy}
            onClick={() => { setError(''); startingInputs.current = inputs; variationModal.open(); }}><Plus size={15} /> {t('lab.addVariation')}</button>
          <VariationHistory ref={historyPanel} entries={entries} active={selected} baseline={base?.plan} settings={base?.catalog.settings ?? {}} version={version} disabled={!!busy}
            select={entry => { selectVariation(entry); showExplorer(); }} />
        </div>
        <div role="status" className={announcement ? 'alert alert-success small py-2 px-3 mb-0' : 'visually-hidden'}>
          {announcement && <><CheckCircle2 size={15} className="me-1" aria-hidden="true" />{announcement}</>}
        </div>
      </aside>
    </div></div>
    {variationModal.isOpen && base && baseline && <VariationDialog modal={variationModal} target={targetId} database={db} baselineSettings={base.catalog.settings}
      overrides={overrides} version={version} request={base.request} context={base.catalog.context} relations={relations} settings={settings}
      knownReference={dirty ? undefined : active?.result ?? base.plan} busy={busy} error={error} dirty={dirty} canReset={differsFromBaseline}
      check={checkIndex} onRelations={updateRelations} onSettings={updateSettings}
      onReset={() => { updateRelations(baseline.relations); updateSettings(baseline.overrides); }}
      onCancel={cancelVariation} onRun={() => void runScenario()}
      onTryPlan={(plan, trialRelations, setting) => {
        const values = { relations: trialRelations, overrides: { ...overrides, ...setting } };
        addVariation(describeEdits(active ?? baseline, values, t), plan, values);
      }} />}
  </>;
}
