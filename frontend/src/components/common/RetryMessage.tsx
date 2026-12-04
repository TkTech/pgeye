import { useTranslation } from 'react-i18next';

import { FormMessage } from './FormMessage';

export function RetryMessage({ text, onRetry }: { text: string; onRetry: () => void }) {
  const { t } = useTranslation();
  return (
    <div>
      <FormMessage msg={{ kind: 'err', text }} />
      <button type="button" className="btn btn-sm btn-outline-secondary mt-2" onClick={onRetry}>
        {t('common.retry')}
      </button>
    </div>
  );
}
