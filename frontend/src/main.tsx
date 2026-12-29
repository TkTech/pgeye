import { StrictMode, type ReactNode } from 'react';
import { createRoot } from 'react-dom/client';

import { ModalStackProvider } from './contexts/ModalStackProvider';

if (import.meta.env.PROD) {
  window.addEventListener('vite:preloadError', () => {
    if (!navigator.onLine) return;
    const key = 'pgeye.lastChunkReload';
    const now = Date.now();
    try {
      if (now - Number(sessionStorage.getItem(key)) < 60_000) return;
      sessionStorage.setItem(key, String(now));
    } catch {
      return;
    }
    window.location.reload();
  });
}

const root = document.getElementById('root');
if (!root) throw new Error('Missing application root');
const app = createRoot(root);

function render(page: ReactNode) {
  app.render(<StrictMode><ModalStackProvider>{page}</ModalStackProvider></StrictMode>);
}

if (location.pathname.replace(/\/$/, '') === '/app/query-lab') {
  void import('./pages/PublicQueryLab').then(({ PublicQueryLab }) => render(<PublicQueryLab />));
} else {
  void import('./App').then(({ App }) => render(<App />));
}
