import { useCallback, useMemo, useState, type ReactNode } from 'react';
import { ModalStackContext } from './ModalStackContext';

export function ModalStackProvider({ children }: { children: ReactNode }) {
  const [ids, setIds] = useState<string[]>([]);
  const push = useCallback((id: string) => setIds(stack => stack.includes(id) ? stack : [...stack, id]), []);
  // Closing a layer also dismisses any dialogs opened above it.
  const remove = useCallback((id: string) => setIds(stack => {
    const index = stack.indexOf(id);
    return index === -1 ? stack : stack.slice(0, index);
  }), []);
  const value = useMemo(() => ({ ids, push, remove }), [ids, push, remove]);
  return <ModalStackContext.Provider value={value}>{children}</ModalStackContext.Provider>;
}
