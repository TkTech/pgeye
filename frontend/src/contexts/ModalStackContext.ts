import { createContext, useCallback, useContext, useEffect, useId } from 'react';

interface ModalStack {
  ids: readonly string[];
  push: (id: string) => void;
  remove: (id: string) => void;
}

export const ModalStackContext = createContext<ModalStack | null>(null);

export function useModal() {
  const stack = useContext(ModalStackContext);
  if (!stack) throw new Error('useModal must be used inside ModalStackProvider');
  const id = useId();
  const { push, remove, ids } = stack;
  const open = useCallback(() => push(id), [id, push]);
  const close = useCallback(() => remove(id), [id, remove]);
  useEffect(() => close, [close]);
  return { open, close, isOpen: ids.includes(id), isTop: ids.at(-1) === id, depth: ids.indexOf(id) };
}

export type ModalHandle = ReturnType<typeof useModal>;
