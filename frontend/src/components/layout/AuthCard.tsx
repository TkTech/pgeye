import type { ReactNode } from 'react';
import { ThemeToggle } from './ThemeToggle';
import { Wordmark } from './Wordmark';

export function AuthCard({ children }: { children: ReactNode }) {
  return (
    <main className="pg-auth-screen">
      <div className="card pg-auth-card">
        <div className="pg-auth-brand d-flex align-items-center justify-content-between flex-wrap gap-2">
          <Wordmark />
          <ThemeToggle />
        </div>
        {children}
      </div>
    </main>
  );
}
