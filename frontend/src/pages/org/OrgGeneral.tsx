import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useTranslation } from 'react-i18next';

import {
  useDeleteCurrentOrg,
  useGetCurrentOrg,
  useUpdateCurrentOrg,
} from '@/lib/generated/orgs/orgs';
import { useAuth } from '@/contexts/AuthContext';
import { usePasswordConfirm } from '@/components/security/usePasswordConfirm';
import { PasswordConfirmPanel } from '@/components/security/PasswordConfirm';
import { FormMessage, type Message } from '@/components/common/FormMessage';
import { RetryMessage } from '@/components/common/RetryMessage';
import { Spinner } from '@/components/common/Spinner';
import { errText } from '@/lib/errors';

export default function OrgGeneralPage() {
  const navigate = useNavigate();
  const { t } = useTranslation();
  const { refetch: refetchAuth } = useAuth();
  const org = useGetCurrentOrg();
  const update = useUpdateCurrentOrg();
  const del = useDeleteCurrentOrg();
  const [nameDraft, setNameDraft] = useState<string | null>(null);
  const [msg, setMsg] = useState<Message | null>(null);
  const [confirmSlug, setConfirmSlug] = useState('');
  const [delMsg, setDelMsg] = useState<Message | null>(null);
  const delReauth = usePasswordConfirm((err) =>
    setDelMsg({ kind: 'err', text: errText(err, t('common.actionFailed')) }),
  );

  if (!org.data) {
    if (org.isError) {
      return <RetryMessage text={t('org.general.loadFailed')} onRetry={() => void org.refetch()} />;
    }
    return <Spinner />;
  }

  const name = nameDraft ?? org.data.name;

  const canEdit = ['owner', 'admin'].includes(org.data.role);
  const canDelete = org.data.role === 'owner';

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setMsg(null);
    try {
      await update.mutateAsync({ data: { name } });
      org.refetch();
      refetchAuth();
      setNameDraft(null);
      setMsg({ kind: 'ok', text: t('org.general.saved') });
    } catch (err) {
      setMsg({ kind: 'err', text: errText(err, t('common.saveFailed')) });
    }
  };

  const submitDelete = async (e: React.FormEvent) => {
    e.preventDefault();
    setDelMsg(null);
    await delReauth.run(async () => {
      await del.mutateAsync({ data: { confirm_slug: confirmSlug } });
      refetchAuth();
      navigate('/');
    });
  };

  return (
    <div className="d-flex flex-column gap-4 pg-panel">
      <div className="card">
        <div className="card-body">
          <form onSubmit={submit} className="d-flex flex-column gap-3">
            <FormMessage msg={msg} />
            <div>
              <label className="form-label small" htmlFor="org-name">
                {t('org.general.name')}
              </label>
              <input
                id="org-name"
                type="text"
                className="form-control"
                value={name}
                onChange={(e) => setNameDraft(e.target.value)}
                disabled={!canEdit}
              />
            </div>
            <div>
              <label className="form-label small" htmlFor="org-slug">
                {t('org.general.slug')}
              </label>
              <input
                id="org-slug"
                type="text"
                className="form-control"
                value={org.data.slug}
                disabled
              />
            </div>
            {canEdit ? (
              <button type="submit" className="btn btn-primary align-self-start" disabled={update.isPending}>
                {update.isPending ? t('common.loading') : t('org.general.save')}
              </button>
            ) : null}
          </form>
        </div>
      </div>

      {canDelete ? (
        <div className="card border-danger">
          <div className="card-body">
            <h2 className="h6 mb-2 text-danger">{t('org.general.danger')}</h2>
            <h3 className="h6 mb-2">{t('org.general.deleteTitle')}</h3>
            <p className="text-secondary small mb-3">{t('org.general.deleteWarn')}</p>
            <form onSubmit={submitDelete} className="d-flex flex-column gap-3">
              <FormMessage msg={delMsg} />
              <div>
                <label className="form-label small" htmlFor="org-delete-confirm">
                  {t('org.general.deleteConfirm', { slug: org.data.slug })}
                </label>
                <input
                  id="org-delete-confirm"
                  type="text"
                  className="form-control"
                  value={confirmSlug}
                  onChange={(e) => setConfirmSlug(e.target.value)}
                />
              </div>
              <button
                type="submit"
                className="btn btn-outline-danger align-self-start"
                disabled={del.isPending || confirmSlug !== org.data.slug}
              >
                {del.isPending ? t('common.loading') : t('org.general.deleteSubmit')}
              </button>
            </form>
            {delReauth.needsPassword ? (
              <div className="mt-3">
                <PasswordConfirmPanel state={delReauth} />
              </div>
            ) : null}
          </div>
        </div>
      ) : null}
    </div>
  );
}
