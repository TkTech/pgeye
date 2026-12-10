import { useEffect, useRef, useState } from 'react';
import { autocompletion, completionKeymap } from '@codemirror/autocomplete';
import { defaultKeymap, history, historyKeymap } from '@codemirror/commands';
import { bracketMatching, syntaxHighlighting } from '@codemirror/language';
import { PostgreSQL, sql } from '@codemirror/lang-sql';
import { Annotation, Compartment, EditorState, Transaction } from '@codemirror/state';
import { EditorView, keymap, placeholder } from '@codemirror/view';
import { classHighlighter } from '@lezer/highlight';
import { useTranslation } from 'react-i18next';

import { catalogCompletion } from './completions';

const fromParent = Annotation.define<boolean>();

const language = sql({ dialect: PostgreSQL, upperCaseKeywords: true });

export function SqlEditor({ value, onChange, target, database, label: customLabel, readOnly = false }: {
  value: string; onChange: (sql: string) => void; target: string; database: string; label?: string; readOnly?: boolean;
}) {
  const { t } = useTranslation();
  const host = useRef<HTMLDivElement>(null);
  const view = useRef<EditorView | null>(null);
  const initialValue = useRef(value);
  const changed = useRef(onChange);
  const [dialect] = useState(() => new Compartment());
  const [editable] = useState(() => new Compartment());
  const label = customLabel ?? t('planner.sql');
  const hint = t('planner.sqlPlaceholder');
  useEffect(() => { changed.current = onChange; }, [onChange]);
  useEffect(() => {
    if (!host.current) return;
    const editor = new EditorView({
      parent: host.current,
      state: EditorState.create({
        doc: initialValue.current,
        extensions: [
          editable.of(EditorView.editable.of(true)), language, dialect.of([]), syntaxHighlighting(classHighlighter),
          history(), bracketMatching(), autocompletion(),
          keymap.of([...completionKeymap, ...defaultKeymap, ...historyKeymap]),
          EditorView.lineWrapping, placeholder(hint),
          EditorView.contentAttributes.of({ 'aria-label': label, 'aria-multiline': 'true', spellcheck: 'false' }),
          EditorView.updateListener.of(update => {
            if (update.docChanged && !update.transactions.some(tr => tr.annotation(fromParent))) {
              changed.current(update.state.doc.toString());
            }
          }),
        ],
      }),
    });
    view.current = editor;
    return () => { editor.destroy(); view.current = null; };
  }, [dialect, editable, hint, label]);
  useEffect(() => {
    view.current?.dispatch({ effects: editable.reconfigure([EditorState.readOnly.of(readOnly), EditorView.editable.of(!readOnly)]) });
  }, [editable, readOnly, hint, label]);
  useEffect(() => {
    const editor = view.current;
    if (editor && value !== editor.state.doc.toString()) {
      editor.dispatch({ changes: { from: 0, to: editor.state.doc.length, insert: value },
        annotations: [fromParent.of(true), Transaction.addToHistory.of(false)] });
    }
  }, [value, label, hint]);
  useEffect(() => {
    view.current?.dispatch({ effects: dialect.reconfigure(target && database ? PostgreSQL.language.data.of({ autocomplete: catalogCompletion(target, database) }) : []) });
  }, [target, database, dialect, label, hint]);
  return <div className="pg-plan-editor pg-code mt-1" ref={host} />;
}
