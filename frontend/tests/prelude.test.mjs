// Exercise the portal adapter against the same WASM request interface as the browser worker.
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { test } from 'node:test';
import i18n from 'i18next';
import en from '../src/locales/en/common.json' with { type: 'json' };
import { loadPlanner } from 'pgwhatif';
import { applyPrelude, labCatalog, materializedRelations, resizeRows, sameCatalogValue, scenarioSnapshot, snapshot } from '../src/pages/t/planner/engine.ts';

import { indexCandidates } from '../src/pages/t/planner/indexCandidates.ts';
import { groupEvents } from '../src/pages/t/planner/traceGroups.ts';
import { planChanges } from '../src/pages/t/planner/planChanges.ts';
import { plannerSettings, plannerVersions, settingValue } from '../src/pages/t/planner/settings.ts';

await i18n.init({ lng: 'en', resources: { en: { translation: en } } });

const load = version => loadPlanner(version, new URL('.', import.meta.resolve('pgwhatif')), async url => new Response(await readFile(url)));
const engine = await load(18);
const worker = { request: async (_version, request) => engine.request(request) };
const catalog = { relations: [], settings: {}, warnings: [], context: { version: 18 } };

test('comparing a text plan reports added and removed filters', () => {
  const observed = engine.request({ explain: 'Seq Scan on orders  (cost=0.00..20.00 rows=1000 width=4)' }).explain[0].Plan;
  const sql = { 'Node Type': 'Seq Scan', 'Relation Name': 'orders', Schema: 'public', 'Parallel Aware': false, Filter: '(id > 0)' };
  for (const [before, after] of [[observed, sql], [sql, observed]]) {
    assert.deepEqual(planChanges(before, after).map(change => [change.property, change.before, change.after]),
      [['Filter', before.Filter, after.Filter]]);
  }
});

test('a composite primary key supports functional grouping after a prelude', async () => {
  const [table] = await applyPrelude(worker, 18, `
    CREATE TABLE sales.orders (tenant integer, id bigint, label varchar(80), tags text[], PRIMARY KEY (tenant, id))
  `, catalog);
  assert.deepEqual(table.columns.map(c => c.nullable), [false, false, true, true]);
  const sql = 'SELECT tenant, id, label FROM sales.orders GROUP BY tenant, id';
  const plan = engine.request({ sql, snapshot: snapshot([table], {}) });
  assert.deepEqual(plan.explain[0].Plan['Group Key'].sort(), ['orders.id', 'orders.tenant']);
  await assert.rejects(scenarioSnapshot(worker, 18, [table], [{ ...table, indexes: [] }], {}), /constraint/);
  await assert.rejects(scenarioSnapshot(worker, 18, [table], [{ ...table, indexes: [...table.indexes, ...table.indexes] }], {}), /Duplicate index/);
});

test('a scenario index is materialized on the selected partition', async () => {
  const [parent] = await applyPrelude(worker, 18, 'CREATE TABLE public.events (day int, v int)', catalog);
  const events = { ...parent, partition_by: { strategy: 'range', columns: ['day'] } };
  const leaf = { ...parent, name: 'leaf', partition_parent: { schema: 'public', name: 'events', bounds: 'FOR VALUES FROM (0) TO (100000)' },
    rows: 20000, pages: 90, columns: parent.columns.map(c => ({ ...c, n_distinct: -1 })) };
  const apply = (definition, size = {}) => scenarioSnapshot(worker, 18, [events, leaf], [
    { ...events, indexes: [{ name: 'ix', columns: ['day'], definition, ...size }] }, leaf], {});
  const plan = async ddl => engine.request({ sql: 'SELECT * FROM events WHERE day = 7', snapshot: await apply(ddl) }).explain[0].Plan;
  assert.equal((await plan('CREATE INDEX ix ON public.events(day)'))['Index Name'], 'leaf_day_idx');
  assert.equal((await plan('CREATE INDEX ix ON ONLY public.events(day)'))['Node Type'], 'Seq Scan');
  await assert.rejects(apply('CREATE INDEX ix ON public.events(day)', { pages: 2 }), /individual partitions/);
  const existing = { ...events, indexes: [{ name: 'ix', columns: ['day'], definition: 'CREATE INDEX ix ON public.events(day)' }] };
  await assert.rejects(scenarioSnapshot(worker, 18, [existing, leaf], [
    { ...existing, indexes: [{ ...existing.indexes[0], pages: 2 }] }, leaf], {}), /individual partitions/);
});

test('adding and removing an index restores the original API inputs', async () => {
  const table = { schema: 'public', name: 'orders', rows: 1000, columns: [
    { name: 'id', type: 'integer', nullable: true, inherited_stats: null, n_distinct: null },
  ], indexes: [], foreign_keys: [] };
  const index = { name: 'by_id', columns: ['id'], definition: 'CREATE INDEX by_id ON public.orders(id)' };
  const captured = labCatalog({ snapshot: { relations: [table], search_path: ['public'], as_of_unix_ms: 123 },
    warnings: [] });
  const draft = [{ ...table, indexes: [index] }];
  const proposed = await scenarioSnapshot(worker, 18, captured.relations, draft, captured.settings, captured.context);
  assert.deepEqual(proposed.search_path, ['public']);
  assert.equal(proposed.as_of_unix_ms, 123);
  const indexed = materializedRelations(proposed.relations, draft);
  assert.equal(sameCatalogValue(indexed, [table]), false);
  const restored = materializedRelations((await scenarioSnapshot(worker, 18, indexed, [table], {})).relations, [table]);
  assert.equal(sameCatalogValue(restored, [table]), true);
});

test('resizing a captured heap overrides its density and preserves index estimates', () => {
  const index = { name: 'by_id', columns: ['id'], rows: 40, pages: 2 };
  const table = { schema: 'public', name: 'orders', rows: 1000, pages: 100, all_visible_pages: 80,
    catalog_tuples: 1000, catalog_pages: 100, columns: [{ name: 'id', type: 'int' }], indexes: [index] };
  for (const scaleHeap of [false, true]) {
    const resized = resizeRows(table, 5000, scaleHeap ? table : undefined);
    assert.equal(resized.pages, scaleHeap ? 500 : 100);
    assert.equal(resized.all_visible_pages, scaleHeap ? 400 : 80);
    assert.deepEqual(resized.indexes, [index]);
    const { explain } = engine.request({ sql: 'SELECT * FROM orders', snapshot: snapshot([resized], {}) });
    assert.equal(explain[0].Plan['Plan Rows'], 5000);
  }
});

test('each version accepts the settings shown in Query Lab', async () => {
  assert.equal(settingValue(18, 'TimeZone', {}, 'GMT', { require_session_timezone: true }), undefined);
  assert.equal(settingValue(18, 'TimeZone', { TimeZone: 'GMT' }, 'GMT', { require_session_timezone: true }), 'GMT');
  for (const version of plannerVersions) {
    const planner = version === 18 ? engine : await load(version);
    const settings = Object.fromEntries(Object.entries(plannerSettings(version)).map(([key, value]) => [key, value.initial]));
    const result = planner.request({ sql: 'SELECT 1', snapshot: { settings } });
    assert.deepEqual(result.warnings, [], String(version));
  }
});

test('trace labels distinguish the same relation number in separate subqueries', async () => {
  const tables = await applyPrelude(worker, 18, 'CREATE TABLE public.orders(id int)', catalog);
  const sql = 'SELECT (SELECT max(id) FROM orders), (SELECT min(id) FROM orders)';
  const result = engine.request({ sql, trace: true, snapshot: snapshot(tables, {}) });
  const { groups, relationName } = groupEvents(result.trace);
  const labels = new Set();
  for (const { block, relations } of groups.values()) {
    for (const id of relations) {
      const label = relationName(block, id);
      if (label.includes('orders')) labels.add(label);
    }
  }
  assert.equal(labels.size, 2);
});

test('index suggestions distinguish same-named tables across schemas', async () => {
  const tables = await applyPrelude(worker, 18, 'CREATE TABLE sales.orders(id int); CREATE TABLE archive.orders(id int)', catalog);
  for (const table of tables) {
    table.rows = 100000;
    table.columns[0].n_distinct = -1;
  }
  const sql = 'SELECT * FROM sales.orders a CROSS JOIN archive.orders b WHERE a.id=$1 AND b.id=$2';
  const result = engine.request({ sql, mode: 'generic', trace: true, snapshot: snapshot(tables, {}) });
  assert.deepEqual(indexCandidates(result, tables).map(c => [c.relation.schema, c.column]).sort(),
    [['archive', 'id'], ['sales', 'id']]);
});

test('a partial index on the filter column still allows a useful full-index suggestion', async () => {
  const [orders] = await applyPrelude(worker, 18, `
    CREATE TABLE public.orders (customer_id int, status int);
    CREATE INDEX active_customer ON public.orders (customer_id) WHERE status = 1
  `, catalog);
  orders.rows = 100000;
  orders.columns[0].n_distinct = -1;
  orders.indexes[0].columns = ['customer_id'];
  const request = { sql: 'SELECT * FROM orders WHERE customer_id = $1', mode: 'generic', trace: true };
  const baseline = engine.request({ ...request, snapshot: snapshot([orders], {}) });
  assert.equal(baseline.explain[0].Plan['Node Type'], 'Seq Scan');
  const [candidate] = indexCandidates(baseline, [orders]);
  assert.equal(candidate.column, 'customer_id');
  const edited = [{ ...orders, indexes: [...orders.indexes, candidate.index] }];
  const proposed = await scenarioSnapshot(worker, 18, [orders], edited, {});
  const { explain } = engine.request({ ...request, snapshot: proposed });
  assert.ok(explain[0].Plan['Total Cost'] < baseline.explain[0].Plan['Total Cost']);
  const scan = explain[0].Plan;
  assert.equal((scan.Plans?.[0] ?? scan)['Index Name'], candidate.index.name);

  // A smaller hypothetical copy of the same full B-tree can appear cheaper.
  const [indexed] = materializedRelations(proposed.relations);
  indexed.indexes.find(i => i.name === candidate.index.name).pages = 400000;
  indexed.columns[0].n_distinct = 100;
  const existing = engine.request({ ...request, snapshot: snapshot([indexed], {}) });
  assert.equal(existing.explain[0].Plan['Node Type'], 'Seq Scan');
  assert.deepEqual(indexCandidates(existing, [indexed]), []);
});
