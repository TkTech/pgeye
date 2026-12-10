import { Moon, Sun } from 'lucide-react';
import { useTheme } from '@/lib/theme';
import { useTranslation } from 'react-i18next';

export function ThemeToggle({ className = 'btn btn-sm btn-link p-0 d-inline-flex align-items-center gap-1 text-decoration-none' }: { className?: string }) {
  const { t } = useTranslation();
  const { theme, toggle } = useTheme();
  return (
    <button
      type="button"
      className={className}
      onClick={toggle}
      aria-label={theme === 'dark' ? t('common.themeLight') : t('common.themeDark')}
    >
      {theme === 'dark' ? <Sun size={16} /> : <Moon size={16} />}
    </button>
  );
}
