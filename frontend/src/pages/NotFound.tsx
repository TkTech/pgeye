import { Link, useLocation } from 'react-router-dom';
import { useTranslation } from 'react-i18next';

export default function NotFoundPage() {
  const { t } = useTranslation();
  const location = useLocation();

  return (
    <div
      className="d-flex align-items-center justify-content-center text-center"
      style={{ minHeight: '60vh' }}
    >
      <div className="pg-message-panel">
        <div className="display-1 fw-bold text-secondary mb-2">404</div>
        <h1 className="h4 mb-2">{t('notFound.title')}</h1>
        <p className="small text-secondary mb-4">
          <code>{location.pathname}</code>
        </p>
        <Link to="/" className="btn btn-primary">
          {t('notFound.backHome')}
        </Link>
      </div>
    </div>
  );
}
