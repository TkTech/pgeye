import { useState } from 'react';
import { useTranslation } from 'react-i18next';

import type { PasswordConfirmState } from '@/components/security/usePasswordConfirm';

export function PasswordConfirmPanel({ state }: { state: PasswordConfirmState }) {
  const { t } = useTranslation();
  const [secret, setSecret] = useState('');
  const byCode = state.kind === 'code';
  const label = byCode ? t('security.confirm.code') : t('security.confirm.password');

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    await state.confirm(secret);
    setSecret('');
  };

  return (
    <form onSubmit={submit} className="border rounded p-3 d-flex flex-column gap-2">
      <div className="small">
        {byCode ? t('security.confirm.promptCode') : t('security.confirm.prompt')}
      </div>
      {state.error ? <div className="alert alert-danger py-2 mb-0">{state.error}</div> : null}
      <input
        type={byCode ? 'text' : 'password'}
        inputMode={byCode ? 'numeric' : undefined}
        autoComplete={byCode ? 'one-time-code' : 'current-password'}
        required
        autoFocus
        className="form-control"
        aria-label={label}
        placeholder={label}
        value={secret}
        onChange={(e) => setSecret(e.target.value)}
      />
      <div className="d-flex gap-2">
        <button type="submit" className="btn btn-sm btn-primary" disabled={state.busy}>
          {state.busy ? t('common.loading') : t('security.confirm.submit')}
        </button>
        <button type="button" className="btn btn-sm btn-outline-secondary" disabled={state.busy} onClick={state.cancel}>
          {t('common.cancel')}
        </button>
      </div>
    </form>
  );
}
