import { createContext } from 'react';

export type Extent = [min: number, max: number];

export interface ComparePane {
  period: 'current' | 'previous';
  zoomShiftMs: number;
  peerExtent: Extent | null;
  reportExtent: (extent: Extent | null) => void;
}

export const ComparePaneContext = createContext<ComparePane | null>(null);
