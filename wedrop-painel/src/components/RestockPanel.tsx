import React, { useState } from 'react';
import { PackagePlus, Flame } from 'lucide-react';
import { AnalyticsReposicao } from '../types/wedrop';
import { formatEventDateTime } from '../utils/dates';
import { formatInt } from '../utils/status';
import { SortableTableHeader, nextTableSort, sortTableRows, TableSortState } from './SortableTableHeader';
import { TablePagination } from './TablePagination';

const PAGE_SIZE = 20;

interface RestockPanelProps {
  reposicoes: AnalyticsReposicao[];
  isLoading: boolean;
  days: number;
}

/** Acima deste percentual do lote vendido, o produto é destacado como venda rápida. */
export const FAST_SELLING_PERCENT = 50;

export const RestockPanel: React.FC<RestockPanelProps> = ({ reposicoes, isLoading, days }) => {
  const [sortState, setSortState] = useState<TableSortState | null>(null);
  const [page, setPage] = useState(1);
  const sortedReposicoes = sortTableRows(reposicoes, sortState, (row, key) => {
    switch (key) {
      case 'product': return row.produto;
      case 'restocked_at': return row.ultima_reposicao ? Date.parse(row.ultima_reposicao) : null;
      case 'quantity': return row.qtd_reposta;
      case 'sold': return row.vendido_desde_reposicao;
      case 'balance': return row.saldo_atual;
      case 'percent': return row.percentual_vendido;
      default: return null;
    }
  });
  const totalPages = Math.max(1, Math.ceil(sortedReposicoes.length / PAGE_SIZE));
  const visibleReposicoes = sortedReposicoes.slice((page - 1) * PAGE_SIZE, page * PAGE_SIZE);
  const handleSort = (key: string) => {
    setSortState((current) => nextTableSort(current, key));
    setPage(1);
  };

  return (
    <div className="bg-card p-5 rounded-xl border border-theme shadow-2xs mb-8">
      <div className="mb-4">
        <h2 className="text-base font-bold text-theme flex items-center gap-2">
          <PackagePlus className="w-4 h-4 text-accent" />
          <span>Reposições recentes</span>
        </h2>
        <p className="text-xs text-muted">
          Reposições detectadas nos últimos {days} dias e quanto do lote já foi vendido desde a entrada.
        </p>
      </div>

      {reposicoes.length === 0 ? (
        <div className="py-8 text-center text-xs text-muted">
          {isLoading ? 'Carregando reposições...' : `Nenhuma reposição detectada nos últimos ${days} dias.`}
        </div>
      ) : (
        <div>
        <div className="overflow-x-auto">
          <table className="min-w-full text-left text-xs">
            <thead className="text-[11px] uppercase text-muted border-b border-theme">
              <tr>
                <SortableTableHeader sortKey="product" sortState={sortState} onSort={handleSort} className="px-3 py-2">Produto</SortableTableHeader>
                <SortableTableHeader sortKey="restocked_at" sortState={sortState} onSort={handleSort} className="px-3 py-2">Reposição em</SortableTableHeader>
                <SortableTableHeader sortKey="quantity" sortState={sortState} onSort={handleSort} align="right" className="px-3 py-2">Qtd reposta</SortableTableHeader>
                <SortableTableHeader sortKey="sold" sortState={sortState} onSort={handleSort} align="right" className="px-3 py-2">Vendidos após reposição</SortableTableHeader>
                <SortableTableHeader sortKey="balance" sortState={sortState} onSort={handleSort} align="right" className="px-3 py-2">Saldo atual</SortableTableHeader>
                <SortableTableHeader sortKey="percent" sortState={sortState} onSort={handleSort} className="px-3 py-2 min-w-[160px]">% do lote vendido</SortableTableHeader>
              </tr>
            </thead>
            <tbody>
              {visibleReposicoes.map((row) => {
                const percent = Math.min(100, Math.max(0, row.percentual_vendido));
                const fast = row.alto_giro || percent >= FAST_SELLING_PERCENT;
                return (
                  <tr
                    key={row.product_id}
                    className={`border-b border-theme/40 ${fast ? 'bg-amber-50/70 dark:bg-amber-950/20' : ''}`}
                  >
                    <td className="px-3 py-2">
                      <div className="font-semibold text-theme flex items-center gap-1.5">
                        {fast && <Flame className="w-3.5 h-3.5 text-amber-600 shrink-0" />}
                        {row.produto || '—'}
                      </div>
                      <div className="text-[10px] text-muted font-mono">{row.product_id}</div>
                    </td>
                    <td className="px-3 py-2 whitespace-nowrap">{formatEventDateTime(row.ultima_reposicao)}</td>
                    <td className="px-3 py-2 text-right">{formatInt(row.qtd_reposta)}</td>
                    <td className="px-3 py-2 text-right font-bold">{formatInt(row.vendido_desde_reposicao)}</td>
                    <td className="px-3 py-2 text-right">
                      {row.saldo_atual === null ? '—' : formatInt(row.saldo_atual)}
                    </td>
                    <td className="px-3 py-2">
                      <div className="flex items-center gap-2">
                        <div className="flex-1 h-2 rounded-full bg-card-secondary overflow-hidden">
                          <div
                            className={`h-full rounded-full ${fast ? 'bg-amber-500' : 'bg-accent'}`}
                            style={{ width: `${percent}%` }}
                          />
                        </div>
                        <span className="w-12 text-right font-bold">
                          {percent.toFixed(1).replace('.', ',')}%
                        </span>
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
        <TablePagination
          page={page}
          totalPages={totalPages}
          totalItems={reposicoes.length}
          onPageChange={setPage}
          itemLabel="reposições"
        />
        </div>
      )}
    </div>
  );
};
