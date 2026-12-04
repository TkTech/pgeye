import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';

import { endSessions, listSessions } from '@/lib/allauth';
import { errText } from '@/lib/errors';
import { usePasswordConfirm } from '@/components/security/usePasswordConfirm';
import { PasswordConfirmPanel } from '@/components/security/PasswordConfirm';
import { FormMessage, type Message } from '@/components/common/FormMessage';
import { Spinner } from '@/components/common/Spinner';
import { StatusBadge } from '@/components/common/StatusBadge';

export function SessionsSection() {
  const { t } = useTranslation();
  const [msg, setMsg] = useState<Message | null>(null);
  const [ending, setEnding] = useState(false);
  const sessions = useQuery({ queryKey: ['sessions'], queryFn: listSessions });
  const reauth = usePasswordConfirm((err) =>
    setMsg({ kind: 'err', text: errText(err, t('common.failed')) }),
  );

  const others = (sessions.data ?? []).filter((s) => !s.is_current);

  const signOutOthers = async () => {
    setMsg(null);
    setEnding(true);
    try {
      await reauth.run(async () => {
        await endSessions(others.map((s) => s.id));
        setMsg({ kind: 'ok', text: t('security.sessions.signedOut') });
        await sessions.refetch();
      });
    } finally {
      setEnding(false);
    }
  };

  return (
    <div className="card">
      <div className="card-body d-flex flex-column gap-3">
        <h2 className="h6 mb-0">{t('security.sessions.title')}</h2>
        {sessions.isLoading ? <Spinner ariaLabel={t('common.loading')} /> : null}
        <FormMessage
          msg={
            sessions.isError
              ? { kind: 'err', text: errText(sessions.error, t('common.failed')) }
              : null
          }
        />
        <FormMessage msg={msg} />
        {reauth.needsPassword ? <PasswordConfirmPanel state={reauth} /> : null}
        <ul className="list-unstyled mb-0">
          {(sessions.data ?? []).map((s) => (
            <li key={s.id} className="d-flex flex-column border-bottom py-2">
              <div className="text-break">
                {s.user_agent}{' '}
                {s.is_current ? (
                  <StatusBadge tone="success">{t('security.sessions.current')}</StatusBadge>
                ) : null}
              </div>
              <div className="text-secondary small">
                {s.ip} · {t('security.sessions.started')}:{' '}
                {new Date(s.created_at * 1000).toLocaleString()}
              </div>
            </li>
          ))}
        </ul>
        {others.length > 0 ? (
          <button
            type="button"
            className="btn btn-sm btn-outline-danger align-self-start"
            disabled={ending || reauth.needsPassword}
            onClick={signOutOthers}
          >
            {ending ? t('common.loading') : t('security.sessions.signOutOthers')}
          </button>
        ) : null}
      </div>
    </div>
  );
}
