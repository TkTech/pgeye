import { StreamLanguage } from '@codemirror/language';
import { toml } from '@codemirror/legacy-modes/mode/toml';
import { useState } from 'react';
import { useTranslation } from 'react-i18next';

import { buildTomlConfig, generateAgentPassword } from '@/lib/agentConfig';
import { CopyButton } from './common/CopyButton';
import { DetailCard } from './common/DetailCard';
import { HighlightedCode } from './common/HighlightedCode';
import { HighlightedSql } from './common/HighlightedSql';

const tomlLanguage = StreamLanguage.define(toml);

export function AgentSetup({ name, ingestToken }: { name: string; ingestToken?: string }) {
  const { t } = useTranslation();
  const [password] = useState(generateAgentPassword);
  const roleCommands = `CREATE ROLE pgeye_agent LOGIN PASSWORD '${password}';
GRANT pg_monitor TO pgeye_agent;
ALTER ROLE pgeye_agent SET default_transaction_read_only = on;`;
  const config = buildTomlConfig(name, password, ingestToken);

  return (
    <>
      <DetailCard
        title={t('targets.agentRole.title')}
        actions={<CopyButton text={roleCommands} label={t('common.copy')} />}
      >
        <p>{t('targets.agentRole.instructions')}</p>
        <pre className="mb-0"><code><HighlightedSql text={roleCommands} /></code></pre>
      </DetailCard>

      <DetailCard
        title={t('targets.created.configLabel')}
        actions={<CopyButton text={config} label={t('common.copy')} />}
      >
        <pre className="mb-0"><code><HighlightedCode language={tomlLanguage} text={config} /></code></pre>
      </DetailCard>
    </>
  );
}
