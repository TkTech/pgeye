function tomlString(value: string): string {
  return JSON.stringify(value).replaceAll('\u007f', '\\u007f');
}

export function generateAgentPassword(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(24));
  return Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('');
}

export function buildTomlConfig(name: string, password: string, token?: string): string {
  const tokenLine = token ?? '<paste your ingest token here>';
  return `endpoint = "${window.location.origin}/api/ingest/v1/snapshots"

[[server]]
name = ${tomlString(name)}
dsn = "postgres://pgeye_agent:${encodeURIComponent(password)}@HOST:5432/postgres"
token = ${tomlString(tokenLine)}
`;
}
