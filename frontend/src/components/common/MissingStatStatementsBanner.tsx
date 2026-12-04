import { Link } from 'react-router-dom';
import { Trans } from 'react-i18next';
import { useGetTarget } from '@/lib/generated/targets/targets';
import type { TargetOut } from '@/lib/generated/models';

interface Props {
  targetId: string;
}

export function MissingStatStatementsBanner({ targetId }: Props) {
  const { data: target } = useGetTarget<TargetOut>(targetId);
  const si = (target?.server_info ?? {}) as Record<string, unknown>;
  if (si.pg_stat_statements_present !== false) return null;
  return (
    <div className="alert alert-warning py-2 small">
      <Trans
        i18nKey="queries.missingStatStatements"
        components={{
          strong: <strong />,
          code: <code />,
          cfg: <Link to={`/t/${targetId}/configuration`} className="alert-link" />,
        }}
      />
    </div>
  );
}
