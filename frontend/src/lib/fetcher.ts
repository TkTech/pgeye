export class ApiError<TBody = unknown> extends Error {
  status: number;
  detail?: string;
  body?: TBody;
  constructor(status: number, message: string, body?: TBody) {
    super(message);
    this.status = status;
    if (body !== undefined) this.body = body;
    if (body && typeof body === 'object' && 'detail' in body && typeof body.detail === 'string') {
      this.detail = body.detail;
    }
  }
}

let activeOrgSlug: string | null = null;

export function setActiveOrg(slug: string | null): void {
  activeOrgSlug = slug;
}

export function readCookie(name: string): string | null {
  const parts = document.cookie ? document.cookie.split('; ') : [];
  for (const part of parts) {
    const eq = part.indexOf('=');
    if (eq > -1 && part.slice(0, eq) === name) {
      return decodeURIComponent(part.slice(eq + 1));
    }
  }
  return null;
}

export async function pgeyeFetch<T>(url: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  if (!headers.has('Accept')) headers.set('Accept', 'application/json');
  const csrf = readCookie('pgeye_csrf');
  if (csrf) headers.set('X-CSRFToken', csrf);
  if (activeOrgSlug) headers.set('X-Pgeye-Org', activeOrgSlug);

  const res = await fetch(url, {
    ...init,
    credentials: 'include',
    headers,
  });

  if (res.status === 204) return undefined as T;

  const text = await res.text();
  let parsed: unknown;
  try {
    parsed = text ? JSON.parse(text) : undefined;
  } catch {
    parsed = text;
  }

  if (!res.ok) {
    const msg =
      (parsed && typeof parsed === 'object'
        ? (parsed as { detail?: string }).detail
        : undefined) ??
      res.statusText ??
      'Request failed';
    throw new ApiError(res.status, msg as string, parsed);
  }

  return parsed as T;
}

export default pgeyeFetch;
