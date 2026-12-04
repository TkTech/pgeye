import { useLayoutEffect, useMemo, useState, type ReactNode } from 'react';
import { ThemeContext, type Theme, type ThemeContextValue } from '@/lib/theme';

function stored(key: string) {
  try { return localStorage.getItem(key); } catch { return null; }
}

function persist(key: string, value: string) {
  try { localStorage.setItem(key, value); } catch { /* Storage can be disabled. */ }
}

const STORAGE_KEY = 'pgeye.theme';

function readInitial(): Theme {
  if (typeof window === 'undefined') return 'light';
  const saved = stored(STORAGE_KEY);
  if (saved === 'light' || saved === 'dark') return saved;
  return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
}

export function ThemeProvider({ children }: { children: ReactNode }) {
  const [theme, setThemeState] = useState<Theme>(readInitial);

  useLayoutEffect(() => {
    document.documentElement.setAttribute('data-bs-theme', theme);
  }, [theme]);

  const value = useMemo<ThemeContextValue>(() => {
    const setTheme = (t: Theme) => {
      persist(STORAGE_KEY, t);
      document.documentElement.setAttribute('data-bs-theme', t);
      setThemeState(t);
    };
    return {
      theme,
      toggle: () => setTheme(theme === 'dark' ? 'light' : 'dark'),
      setTheme,
    };
  }, [theme]);

  return <ThemeContext.Provider value={value}>{children}</ThemeContext.Provider>;
}
