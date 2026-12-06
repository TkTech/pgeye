import type { CompletionContext } from '@codemirror/autocomplete';
import { PostgreSQL, schemaCompletionSource } from '@codemirror/lang-sql';
import { syntaxTree } from '@codemirror/language';
import { plannerCompletions } from '@/lib/generated/collection/collection';
import type { PlannerCompletionsParams } from '@/lib/generated/models';

type SqlNode = ReturnType<typeof syntaxTree>['topNode'];

function identifier(text: string) {
  return text.startsWith('"') ? text.slice(1).replace(/"$/, '').replaceAll('""', '"') : text.toLowerCase();
}

function parts(node: SqlNode, context: CompletionContext) {
  const result: string[] = [];
  for (let part = node.firstChild; part; part = part.nextSibling) {
    if (part.name.endsWith('Identifier')) result.push(identifier(context.state.sliceDoc(part.from, part.to)));
  }
  return result;
}

// Resolve an alias in this statement before requesting the underlying table's columns.
function aliasPath(node: SqlNode, name: string, context: CompletionContext) {
  let statement: SqlNode | null = node;
  while (statement && statement.name !== 'Statement') statement = statement.parent;
  const text = (n: SqlNode) => context.state.sliceDoc(n.from, n.to);
  for (let token = statement?.firstChild; token; token = token.nextSibling) {
    if (!token.name.endsWith('Identifier') || identifier(text(token)) !== name) continue;
    let relation = token.prevSibling;
    if (relation && text(relation).toUpperCase() === 'AS') relation = relation.prevSibling;
    if (!relation?.name.endsWith('Identifier') || !relation.prevSibling ||
        !['FROM', 'JOIN', ','].includes(text(relation.prevSibling).toUpperCase())) continue;
    return relation.name === 'CompositeIdentifier' ? parts(relation, context) : [identifier(text(relation))];
  }
}

export function catalogCompletion(target: string, database: string) {
  return async (context: CompletionContext) => {
    if (!database) return null;
    const node = syntaxTree(context.state).resolveInner(context.pos, -1);
    const word = node.name.endsWith('Identifier') || node.name === 'Keyword';
    if (!word && node.name !== '.' && !context.explicit) return null;
    if (['String', 'LineComment', 'BlockComment'].includes(node.name)) return null;
    const prefix = word ? identifier(context.state.sliceDoc(node.from, context.pos)) : '';
    const path = node.parent?.name === 'CompositeIdentifier' ? parts(node.parent, context) : [];
    // Only the qualifiers to the left of the cursor affect this lookup.
    const qualifiers = node.parent?.name === 'CompositeIdentifier'
      ? path.slice(0, node.parent.getChildren('.').filter(dot => dot.to <= context.pos).length) : [];
    const controller = new AbortController();
    context.addEventListener('abort', () => controller.abort(), { onDocChange: true });
    const lookup = (params: Omit<PlannerCompletionsParams, 'database'>) =>
      plannerCompletions(target, { database, ...params }, { signal: controller.signal });
    const [first, second] = qualifiers;
    const alias = first && !second ? aliasPath(node, first, context) : undefined;
    let pages;
    try {
      if (alias?.length || second) {
        const tablePath = alias ?? qualifiers;
        pages = [await lookup({ schema_name: tablePath.length > 1 ? tablePath[0]! : 'public', table: tablePath.at(-1)! })];
      } else if (first) {
        // A single qualifier may name either a schema or a table in public.
        pages = await Promise.all([lookup({ schema_name: first, prefix }), lookup({ table: first })]);
      } else {
        pages = [await lookup({ prefix })];
      }
    } catch {
      // Keyword completion remains available while offline.
      return null;
    }
    if (context.aborted) return null;
    const schemas = new Map<string, Map<string, string[]>>();
    for (const page of pages) {
      for (const name of page.schemas) if (!schemas.has(name)) schemas.set(name, new Map());
      for (const table of page.tables) {
        if (!schemas.has(table.schema_name)) schemas.set(table.schema_name, new Map());
        schemas.get(table.schema_name)!.set(table.name, table.columns);
      }
    }
    const schema = Object.fromEntries([...schemas].map(([name, tables]) => [name, Object.fromEntries(tables)]));
    const result = await schemaCompletionSource({ dialect: PostgreSQL, defaultSchema: 'public', schema })(context);
    // A narrower prefix may reveal names beyond the server's result limit.
    return result && { from: result.from, ...(result.to != null && { to: result.to }), options: result.options };
  };
}
