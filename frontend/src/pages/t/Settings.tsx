import { useRef, useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { useQueryClient } from '@tanstack/react-query';

import {
  useGetTarget,
  useRotateToken,
  useDeleteTarget,
} from '@/lib/generated/targets/targets';
import type { TargetOut } from '@/lib/generated/models';
import { PageHeader } from '@/components/common/PageHeader';
import { CopyButton } from '@/components/common/CopyButton';
import { DetailCard } from '@/components/common/DetailCard';
import { AgentDownloads } from '@/components/AgentDownloads';
import { AgentSetup } from '@/components/AgentSetup';

export default function TargetSettingsPage() {
  const { targetId = '' } = useParams<{ targetId: string }>();
  return <TargetSettings key={targetId} targetId={targetId} />;
}

function TargetSettings({ targetId }: { targetId: string }) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const { data: target } = useGetTarget<TargetOut>(targetId);
  const rotate = useRotateToken<Error>();
  const remove = useDeleteTarget<Error>();
  const dialog = useRef<HTMLDialogElement>(null);
  const [action, setAction] = useState<'rotate' | 'delete'>('rotate');
  const mutation = action === 'rotate' ? rotate : remove;
  const label = action === 'rotate'
    ? t('targets.detail.rotateToken')
    : t('targets.detail.deleteTarget');

  function confirmAction(next: 'rotate' | 'delete') {
    (next === 'rotate' ? rotate : remove).reset();
    setAction(next);
    dialog.current?.showModal();
  }

  function submit() {
    mutation.mutate({ targetId }, {
      onSuccess: () => {
        dialog.current?.close();
        void qc.invalidateQueries();
        if (action === 'delete') navigate('/targets');
      },
    });
  }

  return (
    <>
      <PageHeader title={target?.name ?? '-'} />

      <div className="d-flex flex-column gap-3 pg-panel">
        <DetailCard title={t('targets.agentDownload.title')}>
          <AgentDownloads />
        </DetailCard>

        <AgentSetup name={target?.name ?? ''} />

        <DetailCard title={t('targets.detail.rotateToken')}>
          {rotate.data ? (
            <>
              <div className="alert alert-warning py-2">
                {t('targets.detail.rotateSuccess')}
              </div>
              <div className="d-flex gap-2 align-items-center">
                <code className="flex-grow-1 text-break">{rotate.data.ingest_token}</code>
                <CopyButton text={rotate.data.ingest_token} />
              </div>
            </>
          ) : (
            <button
              type="button"
              className="btn btn-outline-warning"
              onClick={() => confirmAction('rotate')}
              disabled={rotate.isPending}
            >
              {t('targets.detail.rotateToken')}
            </button>
          )}
        </DetailCard>

        <DetailCard title={t('targets.detail.deleteTarget')}>
          <button
            type="button"
            className="btn btn-outline-danger"
            onClick={() => confirmAction('delete')}
            disabled={remove.isPending}
          >
            {t('targets.detail.deleteTarget')}
          </button>
        </DetailCard>
      </div>
      <dialog
        ref={dialog}
        aria-labelledby="target-action-title"
        aria-describedby="target-action-prompt"
        className="border rounded p-4 bg-body text-body"
        onCancel={(event) => { if (mutation.isPending) event.preventDefault(); }}
      >
        <h2 id="target-action-title" className="h5">{label}</h2>
        <p id="target-action-prompt">
          {action === 'rotate' ? t('targets.detail.rotateConfirm') : t('targets.detail.deleteConfirm')}
        </p>
        {mutation.isError && (
          <div role="alert" className="alert alert-danger">
            {mutation.error.message || t('common.unavailable')}
          </div>
        )}
        <div className="d-flex justify-content-end gap-2">
          <button
            type="button"
            className="btn btn-outline-secondary"
            disabled={mutation.isPending}
            onClick={() => dialog.current?.close()}
          >
            {t('common.cancel')}
          </button>
          <button
            type="button"
            className={action === 'rotate' ? 'btn btn-warning' : 'btn btn-danger'}
            disabled={mutation.isPending}
            onClick={submit}
          >
            {label}
          </button>
        </div>
      </dialog>
    </>
  );
}
