import { useState } from 'react';
import { useNavigate, Link } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { useQueryClient } from '@tanstack/react-query';

import { useBillingSummary } from '@/lib/generated/billing/billing';
import { useCreateTarget } from '@/lib/generated/targets/targets';
import type { TargetWithTokenOut } from '@/lib/generated/models';
import { PageHeader } from '@/components/common/PageHeader';
import { CopyButton } from '@/components/common/CopyButton';
import { DetailCard } from '@/components/common/DetailCard';
import { AgentDownloads } from '@/components/AgentDownloads';
import { AgentSetup } from '@/components/AgentSetup';
import { errText } from '@/lib/errors';

export default function AddTargetPage() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const { mutateAsync, isPending } = useCreateTarget();
  const billing = useBillingSummary();
  const billedPerServer = billing.data?.billed_per_server === true;

  const [form, setForm] = useState({ name: '' });
  const [created, setCreated] = useState<TargetWithTokenOut | null>(null);
  const [error, setError] = useState<string | null>(null);

  const onSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    try {
      const result = await mutateAsync({
        data: { name: form.name.trim() },
      });
      setCreated(result);
      qc.invalidateQueries();
    } catch (err) {
      setError(errText(err, t('targets.add.error')));
    }
  };

  if (created) {
    return (
      <>
        <PageHeader title={t('targets.created.title')} />
        <div className="d-flex flex-column gap-3 pg-panel">
          <div className="alert alert-warning mb-0">
            <strong>{t('targets.created.tokenWarning')}</strong>{' '}
            {t('targets.created.tokenWarningDetail')}
          </div>

          <DetailCard title={t('targets.created.tokenLabel')}>
            <div className="d-flex gap-2 align-items-center">
              <code className="flex-grow-1 text-break">{created.ingest_token}</code>
              <CopyButton text={created.ingest_token} />
            </div>
          </DetailCard>

          <AgentSetup name={created.name} ingestToken={created.ingest_token} />

          <DetailCard title={t('targets.agentDownload.title')}>
            <AgentDownloads />
          </DetailCard>

          <div className="d-flex gap-2">
            <button
              type="button"
              className="btn btn-primary"
              onClick={() => navigate(`/t/${created.id}/overview`)}
            >
              {t('targets.created.openTarget')}
            </button>
          </div>
        </div>
      </>
    );
  }

  return (
    <>
      <PageHeader title={t('targets.add.title')} />
      <form onSubmit={onSubmit} className="d-flex flex-column gap-3 pg-panel">
        {error ? <div className="alert alert-danger py-2 mb-0">{error}</div> : null}
        {billedPerServer ? (
          <div className="alert alert-info py-2 mb-0">{t('targets.add.billingNote')}</div>
        ) : null}
        <div>
          <label className="form-label small" htmlFor="target-name">
            {t('targets.add.name')}
          </label>
          <input
            id="target-name"
            autoFocus
            required
            className="form-control"
            value={form.name}
            onChange={(e) => setForm((f) => ({ ...f, name: e.target.value }))}
          />
        </div>
        <div className="d-flex gap-2">
          <button type="submit" className="btn btn-primary" disabled={isPending}>
            {isPending ? t('common.loading') : t('targets.add.submit')}
          </button>
          <Link to="/targets" className="btn btn-outline-secondary">
            {t('common.cancel')}
          </Link>
        </div>
      </form>
    </>
  );
}

