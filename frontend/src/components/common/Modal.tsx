import { useId, useLayoutEffect, useRef, type ReactNode, type Ref } from 'react';
import { createPortal } from 'react-dom';
import type { ModalHandle } from '@/contexts/ModalStackContext';

interface Props {
  modal: ModalHandle;
  title: ReactNode;
  children: ReactNode;
  footer: ReactNode;
  help?: ReactNode;
  headerTabs?: ReactNode;
  bodyRef?: Ref<HTMLDivElement>;
  onDismiss?: () => void;
  describedBy?: string;
  wide?: boolean;
}

export function Modal(props: Props) {
  return props.modal.isOpen ? <OpenModal {...props} /> : null;
}

function OpenModal({ modal, title, help, headerTabs, bodyRef, children, footer, onDismiss = modal.close, describedBy, wide }: Props) {
  const dialog = useRef<HTMLDialogElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const id = useId();
  useLayoutEffect(() => {
    const el = dialog.current!;
    el.showModal();
    const initialFocus = el.querySelector<HTMLElement>(':scope > header [role="tab"][aria-selected="true"]') ?? heading.current;
    initialFocus?.focus({ preventScroll: true });
    return () => el.close();
  }, []);
  return createPortal(<dialog ref={dialog} className={'pg-modal' + (wide ? ' pg-modal-wide' : '')}
    data-stacked={modal.depth > 0} aria-labelledby={id} aria-describedby={describedBy}
    onClose={event => {
      const el = event.currentTarget;
      if (event.target !== el || el.open || !el.isConnected) return;
      // Native dismissal also follows the pending-action guard and draft cleanup.
      el.showModal();
      onDismiss();
    }}
    onCancel={event => {
      event.preventDefault();
      event.stopPropagation();
      if (modal.isTop) onDismiss();
    }}>
    <header className={headerTabs ? 'card-header pg-modal-tab-header' : 'card-header d-flex align-items-center gap-2 px-3 py-2'}>
      <h2 ref={heading} tabIndex={-1} className={headerTabs ? 'visually-hidden' : 'h5 mb-0 text-break'} id={id}>{title}</h2>
      {headerTabs}
      {help}
    </header>
    <div ref={bodyRef} className="pg-modal-body">{children}</div>
    <footer className="border-top p-3">{footer}</footer>
  </dialog>, document.body);
}
