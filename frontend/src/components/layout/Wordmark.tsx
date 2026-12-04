import { useTranslation } from 'react-i18next';

export function Wordmark() {
  const { t } = useTranslation();
  return <span className="pg-wordmark">{t('app.name')}</span>;
}
