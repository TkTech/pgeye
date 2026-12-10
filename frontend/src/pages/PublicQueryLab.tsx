import { useTranslation } from 'react-i18next';
import '@/i18n';
import '@/index.scss';
import { ThemeProvider } from '@/contexts/ThemeProvider';
import { ThemeToggle } from '@/components/layout/ThemeToggle';
import { Experiment } from './t/planner/Experiment';

const exampleSql = 'SELECT customer_id, ordered_at\nFROM orders\nWHERE customer_id = $1\nORDER BY ordered_at DESC;';
const examplePrelude = 'CREATE TABLE orders (\n  id bigint PRIMARY KEY,\n  customer_id bigint NOT NULL,\n  ordered_at timestamptz NOT NULL\n);';

function PublicLab() {
  const { t } = useTranslation();
  return <div className="pg-public-lab">
    <header className="topnav"><div className="container-xl topnav-inner">
      <a href="/" className="pg-wordmark">{t('app.name')}</a><ThemeToggle className="theme-toggle" />
    </div></header>
    <main className="container-xl py-4">
      <Experiment statementSql={exampleSql} initialPrelude={examplePrelude} />
    </main>
  </div>;
}

export function PublicQueryLab() { return <ThemeProvider><PublicLab /></ThemeProvider>; }
