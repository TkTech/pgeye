export type StatementKind = 'read' | 'write' | undefined;

export function parseKind(raw: string | null): StatementKind {
  return raw === 'read' || raw === 'write' ? raw : undefined;
}
