export const databaseEvents = ['settings_changed', 'index_added', 'index_removed', 'analyze', 'autoanalyze'];
export const queryEvents = [...databaseEvents, 'stats_reset', 'query_gap'];

export function annotationScope(...parts: string[]): string {
  return parts.map(part => encodeURIComponent(part).replace(/[!'()*]/g, c =>
    '%' + c.charCodeAt(0).toString(16).toUpperCase())).join('/');
}
