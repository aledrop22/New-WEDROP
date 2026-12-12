import React, { useEffect, useState } from 'react';
import { Copy, X, Check } from 'lucide-react';
import { ScrapeErrorRecord } from '../types/wedrop';
import { formatEventDateTime } from '../utils/dates';
import { formatInt } from '../utils/status';
import { SortableTableHeader, nextTableSort, sortTableRows, TableSortState } from './SortableTableHeader';
import { TablePagination } from './TablePagination';

const PAGE_SIZE = 20;

export type IntegrityTab = 'erros' | 'recuperadas';

interface IntegrityDrawerProps {
  isOpen: boolean;
  onClose: () => void;
  initialTab: IntegrityTab;
  readErrors: ScrapeErrorRecord[];
  recoveredSales: ScrapeErrorRecord[];
}

const ERROR_LABELS: Record<string, string> = {
  scrape_error: 'Erro de leitura',
  timeout: 'Tempo esgotado',
  parse_error: 'Texto não reconhecido',
  stock_mismatch: 'Saldo divergente',
  window_overflow_reconciled: 'Estouro da janela de 10',
};

const detail = (record: ScrapeErrorRecord, key: string): string => {
  const value = record.details_json?.[key];
  if (value === null || value === undefined || value === '') return '—';
  return typeof value === 'number' ? formatInt(value) : String(value);
};

const toNumber = (record: ScrapeErrorRecord, key: string): number => {
  const value = Number(record.details_json?.[key]);
  return Number.isFinite(value) ? value : 0;
};

export const IntegrityDrawer: React.FC<IntegrityDrawerProps> = ({
  isOpen,
  onClose,
  initialTab,
  readErrors,
  recoveredSales,
}) => {
  const [tab, setTab] = useState<IntegrityTab>(initialTab);
  const [copied, setCopied] = useState(false);
  const [sortState, setSortState] = useState<TableSortState | null>(null);
  const [page, setPage] = useState(1);

  useEffect(() => {
    if (isOpen) setTab(initialTab);
  }, [isOpen, initialTab]);

  useEffect(() => {
    if (!copied) return undefined;
    const timer = window.setTimeout(() => setCopied(false), 1800);
    return () => window.clearTimeout(timer);
  }, [copied]);

  if (!isOpen) return null;

  // Alto giro primeiro: quem mais teve venda recuperada aparece no topo.
  const sortedRecovered = [...recoveredSales].sort(
    (a, b) => toNumber(b, 'vendas_recuperadas') - toNumber(a, 'vendas_recuperadas')
  );
  const sortedReadErrors = sortTableRows(readErrors, sortState, (row, key) => {
    switch (key) {
      case 'id': return row.product_id;
      case 'name': return row.product_name;
      case 'reason': return ERROR_LABELS[row.error_type] || row.error_type;
      case 'created_at': return Date.parse(row.created_at);
      case 'recovery': return row.resolved ? 'Recuperado' : `Pendente ${row.attempts}`;
      default: return null;
    }
  });
  const sortedRecoveredSales = sortTableRows(sortedRecovered, sortState, (row, key) => {
    switch (key) {
      case 'id': return row.product_id;
      case 'name': return row.product_name;
      case 'balance': return toNumber(row, 'saldo_atual') - toNumber(row, 'saldo_anterior');
      case 'visible_sales': return toNumber(row, 'vendas_visiveis');
      case 'recovered_sales': return toNumber(row, 'vendas_recuperadas');
      case 'created_at': return Date.parse(row.created_at);
      default: return null;
    }
  });
  const readErrorPages = Math.max(1, Math.ceil(sortedReadErrors.length / PAGE_SIZE));
  const recoveredPages = Math.max(1, Math.ceil(sortedRecoveredSales.length / PAGE_SIZE));
  const visibleReadErrors = sortedReadErrors.slice((page - 1) * PAGE_SIZE, page * PAGE_SIZE);
  const visibleRecoveredSales = sortedRecoveredSales.slice((page - 1) * PAGE_SIZE, page * PAGE_SIZE);
  const handleSort = (key: string) => {
    setSortState((current) => nextTableSort(current, key));
    setPage(1);
  };

  const copyIds = async () => {
    const ids = Array.from(new Set(readErrors.map((row) => row.product_id).filter(Boolean))).join('\n');
    try {
      await navigator.clipboard.writeText(ids);
      setCopied(true);
    } catch {
      setCopied(false);
    }
  };

  const tabButton = (id: IntegrityTab, label: string, count: number) => (
    <button
      type="button"
      onClick={() => {
        setTab(id);
        setPage(1);
        setSortState(null);
      }}
      className={`px-3 py-2 text-xs font-bold border-b-2 transition-colors ${
        tab === id ? 'border-accent text-theme' : 'border-transparent text-muted hover:text-theme'
      }`}
    >
      {label} <span className="ml-1 text-muted">({formatInt(count)})</span>
    </button>
  );

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 backdrop-blur-xs p-4">
      <div className="bg-card rounded-xl shadow-2xl w-full max-w-4xl overflow-hidden border border-theme max-h-[90vh] flex flex-col text-theme">
        <div className="flex items-start justify-between px-6 py-4 border-b border-theme bg-card-secondary">
          <div>
            <span className="text-xs font-bold text-accent uppercase tracking-wider">Integridade da coleta</span>
            <h2 className="text-base font-bold text-theme mt-0.5">Erros de leitura e vendas recuperadas</h2>
            <p className="text-[11px] text-muted mt-0.5">Últimos 7 dias.</p>
          </div>
          <button onClick={onClose} className="text-muted hover:text-theme p-1 rounded-md shrink-0 ml-2" aria-label="Fechar">
            <X className="w-5 h-5" />
          </button>
        </div>

        <div className="flex items-center gap-2 px-4 border-b border-theme">
          {tabButton('erros', 'Erros de Leitura', readErrors.length)}
          {tabButton('recuperadas', 'Vendas Recuperadas via Saldo (Alto Giro)', recoveredSales.length)}
        </div>

        <div className="p-6 overflow-y-auto text-xs">
          {tab === 'erros' && (
            <>
              <div className="flex items-center justify-between mb-3">
                <p className="text-muted">
                  Produtos que não foram lidos. Os que forem lidos na próxima coleta saem desta lista.
                </p>
                <button
                  type="button"
                  onClick={copyIds}
                  disabled={readErrors.length === 0}
                  className="flex items-center gap-1.5 px-3 py-1.5 rounded-md border border-theme bg-card-secondary font-bold hover:text-accent disabled:opacity-50"
                >
                  {copied ? <Check className="w-3.5 h-3.5" /> : <Copy className="w-3.5 h-3.5" />}
                  {copied ? 'IDs copiados' : 'Copiar IDs'}
                </button>
              </div>
              {readErrors.length === 0 ? (
                <div className="py-10 text-center text-muted">Nenhum erro de leitura em aberto.</div>
              ) : (
                <div className="overflow-x-auto">
                  <table className="min-w-full text-left">
                    <thead className="text-[11px] uppercase text-muted border-b border-theme">
                      <tr>
                        <SortableTableHeader sortKey="id" sortState={sortState} onSort={handleSort} className="px-3 py-2">ID</SortableTableHeader>
                        <SortableTableHeader sortKey="name" sortState={sortState} onSort={handleSort} className="px-3 py-2">Nome</SortableTableHeader>
                        <SortableTableHeader sortKey="reason" sortState={sortState} onSort={handleSort} className="px-3 py-2">Motivo</SortableTableHeader>
                        <SortableTableHeader sortKey="created_at" sortState={sortState} onSort={handleSort} className="px-3 py-2">Horário</SortableTableHeader>
                        <SortableTableHeader sortKey="recovery" sortState={sortState} onSort={handleSort} className="px-3 py-2">Recuperação</SortableTableHeader>
                      </tr>
                    </thead>
                    <tbody>
                      {visibleReadErrors.map((row) => (
                        <tr key={row.id} className="border-b border-theme/40">
                          <td className="px-3 py-2 font-mono">{row.product_id || '—'}</td>
                          <td className="px-3 py-2">{row.product_name || '—'}</td>
                          <td className="px-3 py-2">
                            {ERROR_LABELS[row.error_type] || row.error_type}
                            {row.error_message && <div className="text-[10px] text-muted">{row.error_message}</div>}
                          </td>
                          <td className="px-3 py-2 whitespace-nowrap">{formatEventDateTime(row.created_at)}</td>
                          <td className="px-3 py-2 whitespace-nowrap">
                            {row.resolved ? (
                              <span className="font-bold text-emerald-700 dark:text-emerald-300">Recuperado</span>
                            ) : (
                              <span className="font-bold text-amber-700 dark:text-amber-300">
                                Pendente · {formatInt(row.attempts)} tentativa(s)
                              </span>
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
              {readErrors.length > 0 && (
                <TablePagination
                  page={page}
                  totalPages={readErrorPages}
                  totalItems={readErrors.length}
                  onPageChange={setPage}
                  itemLabel="erros"
                />
              )}
            </>
          )}

          {tab === 'recuperadas' && (
            <>
              <p className="text-muted mb-3">
                Vendas que saíram da janela das 10 movimentações do site e foram recuperadas pela diferença de saldo.
                Não têm horário exato.
              </p>
              {sortedRecovered.length === 0 ? (
                <div className="py-10 text-center text-muted">Nenhuma venda recuperada por saldo nos últimos 7 dias.</div>
              ) : (
                <div className="overflow-x-auto">
                  <table className="min-w-full text-left">
                    <thead className="text-[11px] uppercase text-muted border-b border-theme">
                      <tr>
                        <SortableTableHeader sortKey="id" sortState={sortState} onSort={handleSort} className="px-3 py-2">ID</SortableTableHeader>
                        <SortableTableHeader sortKey="name" sortState={sortState} onSort={handleSort} className="px-3 py-2">Nome</SortableTableHeader>
                        <SortableTableHeader sortKey="balance" sortState={sortState} onSort={handleSort} className="px-3 py-2">Saldo anterior → atual</SortableTableHeader>
                        <SortableTableHeader sortKey="visible_sales" sortState={sortState} onSort={handleSort} align="right" className="px-3 py-2">Vendas no histórico</SortableTableHeader>
                        <SortableTableHeader sortKey="recovered_sales" sortState={sortState} onSort={handleSort} align="right" className="px-3 py-2">Vendas recuperadas</SortableTableHeader>
                        <SortableTableHeader sortKey="created_at" sortState={sortState} onSort={handleSort} className="px-3 py-2">Horário</SortableTableHeader>
                      </tr>
                    </thead>
                    <tbody>
                      {visibleRecoveredSales.map((row) => (
                        <tr key={row.id} className="border-b border-theme/40">
                          <td className="px-3 py-2 font-mono">{row.product_id || '—'}</td>
                          <td className="px-3 py-2">{row.product_name || '—'}</td>
                          <td className="px-3 py-2 whitespace-nowrap">
                            {detail(row, 'saldo_anterior')} → {detail(row, 'saldo_atual')}
                          </td>
                          <td className="px-3 py-2 text-right">{detail(row, 'vendas_visiveis')}</td>
                          <td className="px-3 py-2 text-right font-bold text-accent">{detail(row, 'vendas_recuperadas')}</td>
                          <td className="px-3 py-2 whitespace-nowrap">{formatEventDateTime(row.created_at)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
              {sortedRecoveredSales.length > 0 && (
                <TablePagination
                  page={page}
                  totalPages={recoveredPages}
                  totalItems={sortedRecoveredSales.length}
                  onPageChange={setPage}
                  itemLabel="vendas recuperadas"
                />
              )}
            </>
          )}
        </div>
      </div>
    </div>
  );
};
