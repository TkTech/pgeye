import { useCallback, useEffect, useMemo, useState, type ReactNode } from 'react';
import { useSearchParams } from 'react-router-dom';
import { useAuth } from '@/contexts/AuthContext';
import {
  decodeSelection, earliestInstant, encodeSelection, fitSelection, floorToMinute,
  MINUTE, selectionKey, selectionUrlKey, type MetricTier, type TimeSelection,
} from '@/lib/timeSelection';
import { TimeRangeContext } from './TimeRangeContext';

const STORAGE_KEY = 'pgeye.timeRange';
const DEFAULT_SELECTION: TimeSelection = { range: { kind: 'relative', minutes: 24 * 60 }, compare: null };

const currentMinute = () => floorToMinute(Date.now());

function readStored(): TimeSelection | null {
  try {
    return decodeSelection(new URLSearchParams(localStorage.getItem(STORAGE_KEY) ?? ''));
  } catch {
    return null;
  }
}

function writeStored(key: string) {
  try {
    localStorage.setItem(STORAGE_KEY, key);
  } catch {
    // The current selection still applies when storage is unavailable.
  }
}

export function TimeRangeProvider({ children }: { children: ReactNode }) {
  const { organizations, activeOrg } = useAuth();
  const historyMinutes = organizations.find((org) => org.slug === activeOrg)?.limits?.history_minutes ?? null;
  const [search, setSearch] = useSearchParams();
  const [scope, setScope] = useState<MetricTier | null>(null);
  const [now, setNow] = useState(currentMinute);

  useEffect(() => {
    const timer = setInterval(() => setNow(currentMinute()), MINUTE);
    return () => clearInterval(timer);
  }, []);

  const urlKey = selectionUrlKey(search);
  const fromUrl = useMemo(() => decodeSelection(new URLSearchParams(urlKey)), [urlKey]);
  const [held, setHeld] = useState<TimeSelection>(() => fromUrl ?? readStored() ?? DEFAULT_SELECTION);
  const [seenUrlKey, setSeenUrlKey] = useState(urlKey);
  if (urlKey !== seenUrlKey) {
    setSeenUrlKey(urlKey);
    if (fromUrl) setHeld(fromUrl);
  }
  const selection = useMemo(
    () => fitSelection(fromUrl ?? held, now, earliestInstant(now, historyMinutes)),
    [fromUrl, held, now, historyMinutes],
  );
  const key = selectionKey(selection);

  const choose = useCallback(
    (next: TimeSelection, history: 'push' | 'replace' = 'replace') => {
      setHeld(next);
      setSearch((prev) => encodeSelection(next, prev), { replace: history === 'replace' });
    },
    [setSearch],
  );

  useEffect(() => writeStored(key), [key]);

  useEffect(() => {
    if (scope && selectionUrlKey(new URLSearchParams(key)) !== urlKey) {
      setSearch((prev) => encodeSelection(selection, prev), { replace: true });
    }
  }, [scope, key, urlKey, selection, setSearch]);

  const ctx = useMemo(
    () => ({ selection, choose, historyMinutes, now, scope, setScope }),
    [selection, choose, historyMinutes, now, scope],
  );
  return <TimeRangeContext.Provider value={ctx}>{children}</TimeRangeContext.Provider>;
}
