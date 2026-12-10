import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import {
  FloatingPortal,
  autoUpdate,
  flip,
  offset,
  shift,
  useDismiss,
  useFloating,
  useFocus,
  useHover,
  useInteractions,
  useRole,
} from '@floating-ui/react';
import { CircleHelp } from 'lucide-react';

export function HelpTip({ text, label }: { text: string; label?: string }) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const { refs: { setFloating, setReference }, elements, floatingStyles, context } = useFloating({
    open,
    onOpenChange: setOpen,
    placement: 'top',
    middleware: [offset(6), flip(), shift({ padding: 8 })],
    whileElementsMounted: autoUpdate,
  });
  const hover = useHover(context, { move: false, delay: { open: 150 } });
  const focus = useFocus(context);
  const dismiss = useDismiss(context);
  const role = useRole(context, { role: 'tooltip' });
  const { getReferenceProps, getFloatingProps } = useInteractions([hover, focus, dismiss, role]);
  const dialog = elements.domReference?.closest('dialog');

  return (
    <>
      <button
        type="button"
        ref={setReference}
        className="pg-help-tip"
        aria-label={label ?? t('common.whatIsThis')}
        {...getReferenceProps()}
      >
        <CircleHelp size={14} />
      </button>
      {open ? (
        <FloatingPortal {...(dialog && { root: dialog })}>
          <div
            ref={setFloating}
            style={floatingStyles}
            className="pg-help-tip-panel small"
            {...getFloatingProps()}
          >
            {text}
          </div>
        </FloatingPortal>
      ) : null}
    </>
  );
}
