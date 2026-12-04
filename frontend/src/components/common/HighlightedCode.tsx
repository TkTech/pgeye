import { memo } from 'react';
import type { ReactNode } from 'react';

import type { Language } from '@codemirror/language';
import { classHighlighter, highlightTree } from '@lezer/highlight';

const DEFAULT_MAX_CHARS = 20_000;

function highlight(language: Language, text: string, maxChars: number): ReactNode[] {
  const head = text.length > maxChars ? text.slice(0, maxChars) : text;
  const tree = language.parser.parse(head);
  const out: ReactNode[] = [];
  let last = 0;
  highlightTree(tree, classHighlighter, (from, to, classes) => {
    if (from > last) out.push(head.slice(last, from));
    out.push(
      <span key={from} className={classes}>
        {head.slice(from, to)}
      </span>,
    );
    last = to;
  });
  if (last < head.length) out.push(head.slice(last));
  if (head.length < text.length) out.push(text.slice(head.length));
  return out;
}

export const HighlightedCode = memo(function HighlightedCode({
  language,
  text,
  maxChars = DEFAULT_MAX_CHARS,
}: {
  language: Language;
  text: string;
  maxChars?: number | undefined;
}) {
  return <span className="pg-code">{highlight(language, text, maxChars)}</span>;
});
