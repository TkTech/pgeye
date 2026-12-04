import { PostgreSQL } from '@codemirror/lang-sql';

import { HighlightedCode } from './HighlightedCode';

export function HighlightedSql({ text, maxChars }: { text: string; maxChars?: number }) {
  return <HighlightedCode language={PostgreSQL.language} text={text} maxChars={maxChars} />;
}
