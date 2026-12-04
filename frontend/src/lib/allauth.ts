/**
 * Minimal typed client for allauth.headless (browser client).
 *
 * Endpoints live under /_allauth/browser/v1 and share Django's session
 * cookie + CSRF token with the rest of the API, so requests ride the same
 * conventions as pgeye's fetcher. Responses are enveloped as
 * `{status, data?, errors?, meta?}`; errors carry per-param messages that
 * we flatten into an ApiError with the first message as `detail`.
 */

import { ApiError, readCookie } from '@/lib/fetcher';

const BASE = '/_allauth/browser/v1';

interface AllauthError {
  message: string;
  code: string;
  param?: string;
}

interface Envelope {
  status: number;
  data?: unknown;
  errors?: AllauthError[];
  meta?: { is_authenticated?: boolean; secret?: string; totp_url?: string };
}

export interface ProviderConfig {
  id: string;
  name: string;
  flows: string[];
  client_id?: string;
}

export interface AllauthConfig {
  account: { is_open_for_signup: boolean; login_methods: string[] };
  socialaccount?: { providers: ProviderConfig[] };
}

interface PendingFlow {
  id: string;
  is_pending?: boolean;
}

export const REAUTH_REQUIRED = 'reauthentication_required';
export const REAUTH_NO_CREDENTIAL = 'reauthentication_no_credential';

function record(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function strings(value: unknown): value is string[] {
  return Array.isArray(value) && value.every((item: unknown) => typeof item === 'string');
}

function envelope(value: unknown): value is Envelope {
  if (!record(value) || typeof value.status !== 'number') return false;
  const { errors, meta } = value;
  return (errors === undefined || (Array.isArray(errors) && errors.every((error: unknown) =>
    record(error) && typeof error.message === 'string' && typeof error.code === 'string' &&
    (error.param === undefined || typeof error.param === 'string')))) &&
    (meta === undefined || (record(meta) &&
      (meta.is_authenticated === undefined || typeof meta.is_authenticated === 'boolean') &&
      (meta.secret === undefined || typeof meta.secret === 'string') &&
      (meta.totp_url === undefined || typeof meta.totp_url === 'string')));
}

function invalidData(status: number): ApiError {
  return new ApiError(status, 'Unexpected authentication response');
}

async function call(
  method: string,
  path: string,
  body?: Record<string, unknown>,
  opts: { allow?: number[] } = {},
): Promise<Envelope> {
  const headers = new Headers({ Accept: 'application/json' });
  const csrf = readCookie('pgeye_csrf');
  if (csrf) headers.set('X-CSRFToken', csrf);
  if (body !== undefined) headers.set('Content-Type', 'application/json');
  const res = await fetch(`${BASE}${path}`, {
    method,
    credentials: 'include',
    headers,
    ...(body !== undefined && { body: JSON.stringify(body) }),
  });
  const text = await res.text();
  let parsed: unknown;
  try {
    parsed = text ? JSON.parse(text) : { status: res.status };
  } catch {
    throw new ApiError(res.status, res.statusText || 'Request failed');
  }
  if (!envelope(parsed)) throw invalidData(res.status);
  // 401 with meta is allauth's "flow state" response (e.g. right after
  // logout, or a pending verification step) - not an error for callers
  // that only care about session state changes.
  if (
    !res.ok &&
    !(res.status === 401 && parsed.meta) &&
    !opts.allow?.includes(res.status)
  ) {
    const detail = parsed.errors?.[0]?.message ?? res.statusText ?? 'Request failed';
    throw new ApiError(res.status, detail, { detail, errors: parsed.errors });
  }
  return parsed;
}

function authFlows(env: Envelope): PendingFlow[] {
  if (!record(env.data) || env.data.flows === undefined) return [];
  const flows = env.data.flows;
  if (!Array.isArray(flows) || !flows.every((flow: unknown): flow is PendingFlow =>
    record(flow) && typeof flow.id === 'string' &&
    (flow.is_pending === undefined || typeof flow.is_pending === 'boolean'))) throw invalidData(env.status);
  return flows;
}

function pendingFlows(env: Envelope): string[] {
  return authFlows(env).filter((f) => f.is_pending).map((f) => f.id);
}

/** Account-management calls answer 401 + an available `reauthenticate` flow
 * when the reauthentication window has lapsed; surface that as a typed
 * error so the UI can prompt for the password and retry. */
function ensureOk(env: Envelope): Envelope {
  if (env.status === 401 && authFlows(env).some((flow) =>
    ['reauthenticate', 'mfa_reauthenticate'].includes(flow.id) &&
    (env.meta?.is_authenticated || flow.is_pending),
  )) {
    throw new ApiError(401, REAUTH_REQUIRED, { detail: REAUTH_REQUIRED });
  }
  if (env.status >= 400) {
    const detail = env.errors?.[0]?.message ?? 'Request failed';
    throw new ApiError(env.status, detail, { detail, errors: env.errors });
  }
  return env;
}

export async function getAuthConfig(): Promise<AllauthConfig> {
  const { data, status } = await call('GET', '/config');
  if (!record(data) || !record(data.account) || typeof data.account.is_open_for_signup !== 'boolean' ||
      !strings(data.account.login_methods)) throw invalidData(status);
  const account = { is_open_for_signup: data.account.is_open_for_signup, login_methods: data.account.login_methods };
  if (data.socialaccount === undefined) return { account };
  if (!record(data.socialaccount)) throw invalidData(status);
  const providers = data.socialaccount.providers;
  if (!Array.isArray(providers) || !providers.every((p: unknown): p is ProviderConfig =>
    record(p) && typeof p.id === 'string' && typeof p.name === 'string' && strings(p.flows) &&
    (p.client_id === undefined || typeof p.client_id === 'string'))) throw invalidData(status);
  return { account, socialaccount: { providers } };
}

export interface LoginResult {
  authenticated: boolean;
  pendingFlows: string[];
}

export async function login(email: string, password: string): Promise<LoginResult> {
  const env = await call('POST', '/auth/login', { email, password });
  return {
    authenticated: env.meta?.is_authenticated === true,
    pendingFlows: pendingFlows(env),
  };
}

export async function pendingLoginFlows(): Promise<string[]> {
  return pendingFlows(await call('GET', '/auth/session'));
}

export async function mfaAuthenticate(
  code: string,
  step: 'authenticate' | 'reauthenticate' = 'authenticate',
): Promise<void> {
  await call('POST', `/auth/2fa/${step}`, { code });
}

export async function reauthenticate(password: string): Promise<void> {
  ensureOk(await call('POST', '/auth/reauthenticate', { password }));
}

export async function signup(fields: {
  email: string;
  password: string;
  full_name?: string;
  organization_name?: string;
}): Promise<void> {
  await call('POST', '/auth/signup', fields);
}

export async function logout(): Promise<void> {
  // DELETE session returns 401 (anonymous) by design; call() treats
  // meta-carrying 401s as success.
  await call('DELETE', '/auth/session');
}

export async function requestPasswordReset(email: string): Promise<void> {
  await call('POST', '/auth/password/request', { email });
}

export async function resetPassword(key: string, password: string): Promise<void> {
  await call('POST', '/auth/password/reset', { key, password });
}

export async function verifyEmail(key: string): Promise<void> {
  await call('POST', '/auth/email/verify', { key });
}

export async function changePassword(
  currentPassword: string,
  newPassword: string,
): Promise<void> {
  ensureOk(await call('POST', '/account/password/change', {
    current_password: currentPassword,
    new_password: newPassword,
  }));
}

export async function requestEmailChange(email: string): Promise<void> {
  ensureOk(await call('POST', '/account/email', { email }));
}

export async function resendVerification(email: string): Promise<void> {
  ensureOk(await call('PUT', '/account/email', { email }));
}


export interface Authenticator {
  type: string;
  created_at: number;
  last_used_at: number | null;
}

export interface TotpStatus {
  active: boolean;
  secret?: string;
  totpUrl?: string;
}

export async function listAuthenticators(): Promise<Authenticator[]> {
  const { data, status } = ensureOk(await call('GET', '/account/authenticators'));
  if (!Array.isArray(data) || !data.every((a: unknown): a is Authenticator =>
    record(a) && typeof a.type === 'string' && typeof a.created_at === 'number' &&
    (a.last_used_at === null || typeof a.last_used_at === 'number'))) throw invalidData(status);
  return data;
}

export async function getTotpStatus(): Promise<TotpStatus> {
  const env = await call('GET', '/account/authenticators/totp', undefined, {
    allow: [404],
  });
  if (env.status === 404) {
    return { active: false, ...(env.meta?.secret && { secret: env.meta.secret }),
      ...(env.meta?.totp_url && { totpUrl: env.meta.totp_url }) };
  }
  ensureOk(env);
  return { active: true };
}

export async function activateTotp(code: string): Promise<void> {
  ensureOk(await call('POST', '/account/authenticators/totp', { code }));
}

export async function deactivateTotp(): Promise<void> {
  ensureOk(await call('DELETE', '/account/authenticators/totp'));
}

export interface RecoveryCodes {
  unused_codes: string[];
  total_code_count: number;
  unused_code_count: number;
}

export async function getRecoveryCodes(): Promise<RecoveryCodes | null> {
  const env = await call('GET', '/account/authenticators/recovery-codes', undefined, {
    allow: [404],
  });
  if (env.status === 404) return null;
  ensureOk(env);
  const data = env.data;
  if (!record(data) || typeof data.total_code_count !== 'number' || typeof data.unused_code_count !== 'number' ||
      (data.unused_codes !== undefined && !strings(data.unused_codes))) throw invalidData(env.status);
  return { total_code_count: data.total_code_count, unused_code_count: data.unused_code_count,
    unused_codes: data.unused_codes ?? [] };
}

export async function regenerateRecoveryCodes(): Promise<RecoveryCodes | null> {
  ensureOk(await call('POST', '/account/authenticators/recovery-codes'));
  return getRecoveryCodes();
}


export interface UserSession {
  id: number;
  user_agent: string;
  ip: string;
  created_at: number;
  is_current: boolean;
}

export async function listSessions(): Promise<UserSession[]> {
  const { data, status } = ensureOk(await call('GET', '/auth/sessions'));
  if (!Array.isArray(data) || !data.every((s: unknown): s is UserSession =>
    record(s) && typeof s.id === 'number' && typeof s.user_agent === 'string' &&
    typeof s.ip === 'string' && typeof s.created_at === 'number' && typeof s.is_current === 'boolean')) {
    throw invalidData(status);
  }
  return data;
}

export async function endSessions(ids: number[]): Promise<void> {
  ensureOk(await call('DELETE', '/auth/sessions', { sessions: ids }));
}

export function providerRedirect(providerId: string, callbackUrl = '/app/', process: 'login' | 'connect' = 'login'): void {
  const form = document.createElement('form');
  form.method = 'POST';
  form.action = `${BASE}/auth/provider/redirect`;
  const fields: Record<string, string> = {
    provider: providerId,
    callback_url: callbackUrl,
    process,
    csrfmiddlewaretoken: readCookie('pgeye_csrf') ?? '',
  };
  for (const [name, value] of Object.entries(fields)) {
    const input = document.createElement('input');
    input.type = 'hidden';
    input.name = name;
    input.value = value;
    form.appendChild(input);
  }
  document.body.appendChild(form);
  form.submit();
}


export async function disconnectProvider(provider: string, account: string): Promise<void> {
  ensureOk(await call('DELETE', '/account/providers', { provider, account }));
}
