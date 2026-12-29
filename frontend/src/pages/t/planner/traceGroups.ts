import type { TraceEvent } from './engine';

export function groupEvents(events: TraceEvent[]) {
  const names = new Map<string, string | null>();
  const groups = new Map<number, { block: number; relations: number[]; comparisons: TraceEvent[]; paths: TraceEvent[] }>();
  for (const event of events) {
    if (event.kind === 'relation' && event.number != null && event.name) {
      const key = `${event.query_block ?? 0}/${event.number}`;
      const previous = names.get(key);
      names.set(key, previous === undefined || previous === event.name ? event.name : null);
    }
    if (event.group == null || !event.relations) continue;
    let group = groups.get(event.group);
    if (!group) {
      group = { block: event.query_block ?? 0, relations: event.relations, comparisons: [], paths: [] };
      groups.set(event.group, group);
    }
    if (event.kind === 'comparison') group.comparisons.push(event);
    else if (event.kind === 'path') group.paths.push(event);
  }
  const counts = new Map<string, number>();
  for (const name of names.values()) if (name) counts.set(name, 1 + (counts.get(name) ?? 0));
  const relationName = (block: number, id: number) => {
    const name = names.get(`${block}/${id}`);
    const ref = block ? `#${block}.${id}` : `#${id}`;
    if (!name) return ref;
    return (counts.get(name) ?? 0) > 1 ? `${name} (${ref})` : name;
  };
  return { groups, relationName };
}
