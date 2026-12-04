import { useTranslation } from 'react-i18next';

import { oneOf } from '@/lib/i18nKeys';

import { LANGUAGES } from './vocab';

import { CopyButton } from '@/components/common/CopyButton';
import { HighlightedSql } from '@/components/common/HighlightedSql';


export type RemediationBlock =
  | { kind: 'prose'; text: string }
  | {
      kind: 'snippet';
      language: string;
      code: string;
      caption?: string;
      caution?: string;
    };

export function Remediation({ blocks }: { blocks: RemediationBlock[] }) {
  const { t } = useTranslation();
  if (!blocks?.length) return null;

  const snippets = blocks.filter((b) => b.kind === 'snippet');
  const allCode = snippets.map((b) => (b.kind === 'snippet' ? b.code : '')).join('\n\n');

  return (
    <>
      <div className="d-flex align-items-center justify-content-between mb-2">
        <span className="small fw-medium">{t('advisor.suggestedFix')}</span>
        {snippets.length > 1 ? (
          <CopyButton text={allCode} label={t('advisor.copyAll')} />
        ) : null}
      </div>

      {blocks.map((block, i) =>
        block.kind === 'prose' ? (
          <p key={i} className="small mb-3">
            {block.text}
          </p>
        ) : (
          <div key={i} className="mb-3">
            <div className="d-flex align-items-center justify-content-between gap-2 mb-1">
              <span className="small text-secondary">
                {block.caption || t(`advisor.language.${oneOf(block.language, LANGUAGES, 'sql')}`)}
              </span>
              <CopyButton text={block.code} />
            </div>
            <pre className="bg-body-tertiary rounded p-3 small mb-0 text-wrap">
              {block.language === 'sql' ? <HighlightedSql text={block.code} /> : block.code}
            </pre>
            {block.caution ? (
              <div className="alert alert-warning py-2 mb-0 small mt-2">{block.caution}</div>
            ) : null}
          </div>
        ),
      )}
    </>
  );
}
