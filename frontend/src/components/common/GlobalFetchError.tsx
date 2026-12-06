import { useEffect, useState } from 'react';
import { notifyManager, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { AlertTriangle } from 'lucide-react';

import { anyQueryErrored } from '@/lib/fetchStatus';

export function GlobalFetchError() {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const [errored, setErrored] = useState(false);

  useEffect(() => {
    const cache = queryClient.getQueryCache();
    const update = () => setErrored(anyQueryErrored(cache.getAll()));
    update();
    // Query observers can register while another component is rendering.
    return cache.subscribe(notifyManager.batchCalls(update));
  }, [queryClient]);

  if (!errored) return null;

  return (
    <div className="alert alert-warning d-flex align-items-center gap-2 mb-3" role="alert">
      <AlertTriangle size={18} strokeWidth={2} className="flex-shrink-0" />
      <span>{t('common.fetchError')}</span>
    </div>
  );
}
