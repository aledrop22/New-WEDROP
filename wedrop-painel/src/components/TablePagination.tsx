import React from 'react';
import { formatInt } from '../utils/status';

interface TablePaginationProps {
  page: number;
  totalPages: number;
  totalItems: number;
  onPageChange: (page: number) => void;
  itemLabel?: string;
}

export const TablePagination: React.FC<TablePaginationProps> = ({
  page,
  totalPages,
  totalItems,
  onPageChange,
  itemLabel = 'itens',
}) => (
  <div className="flex items-center justify-between border-t border-theme px-4 py-3 text-xs text-muted">
    <span>{formatInt(totalItems)} {itemLabel}</span>
    {totalPages > 1 && (
      <div className="flex items-center gap-2">
        <button
          type="button"
          disabled={page <= 1}
          onClick={() => onPageChange(Math.max(1, page - 1))}
          className="rounded border border-theme px-2.5 py-1 disabled:opacity-40"
        >
          Anterior
        </button>
        <span>{page} / {totalPages}</span>
        <button
          type="button"
          disabled={page >= totalPages}
          onClick={() => onPageChange(Math.min(totalPages, page + 1))}
          className="rounded border border-theme px-2.5 py-1 disabled:opacity-40"
        >
          Próxima
        </button>
      </div>
    )}
  </div>
);
