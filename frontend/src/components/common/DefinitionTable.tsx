import type { ReactNode } from 'react';

export interface Definition {
  id: string;
  term: ReactNode;
  value: ReactNode;
}

interface Props {
  caption: string;
  rows: Definition[];
  termWidth?: string;
  className?: string;
}

export function DefinitionTable({ caption, rows, termWidth = '50%', className }: Props) {
  return (
    <table className={`table table-sm mb-0${className ? ` ${className}` : ''}`}>
      <caption className="visually-hidden">{caption}</caption>
      <tbody>
        {rows.map((row) => (
          <tr key={row.id}>
            <th scope="row" className="fw-normal text-secondary" style={{ width: termWidth }}>
              {row.term}
            </th>
            <td>{row.value}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
