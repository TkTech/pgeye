import { Menu, X } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { Link } from 'react-router-dom';

import { TimeRangeControl } from './timeRange/TimeRangeControl';
import { Wordmark } from './Wordmark';

export function Topbar({ menuOpen, onToggleMenu }: { menuOpen: boolean; onToggleMenu: () => void }) {
  const { t } = useTranslation();
  return (
    <header className="pg-topbar">
      <Link to="/targets" className="link-body-emphasis text-decoration-none">
        <Wordmark />
      </Link>
      <button
        type="button"
        className="btn btn-sm btn-outline-secondary d-md-none ms-auto"
        aria-label={t('nav.menu')}
        aria-controls="pg-navigation"
        aria-expanded={menuOpen}
        onClick={onToggleMenu}
      >
        {menuOpen ? <X size={18} /> : <Menu size={18} />}
      </button>
      <div className="pg-topbar-range">
        <TimeRangeControl />
      </div>
    </header>
  );
}
