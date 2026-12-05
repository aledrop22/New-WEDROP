import React from 'react';
import { PackagePlus, Flame } from 'lucide-react';
import { AnalyticsReposicao } from '../types/wedrop';
import { formatEventDateTime } from '../utils/dates';
import { formatInt } from '../utils/status';

interface RestockPanelProps {
  reposicoes: AnalyticsReposicao[];
  isLoading: boolean;
  days: number;
}

/** Acima deste percentual do lote vendido, o produto é destacado como venda rápida. */
export const FAST_SELLING_PERCENT = 50;

export const RestockPanel: React.FC<RestockPanelProps> = ({ reposicoes, isLoading, days }) => {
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
        <div className="overflow-x-auto">
          <table className="min-w-full text-left text-xs">
            <thead className="text-[11px] uppercase text-muted border-b border-theme">
              <tr>
                <th className="px-3 py-2">Produto</th>
                <th className="px-3 py-2">Reposição em</th>
                <th className="px-3 py-2 text-right">Qtd reposta</th>
                <th className="px-3 py-2 text-right">Vendidos após reposição</th>
                <th className="px-3 py-2 text-right">Saldo atual</th>
                <th className="px-3 py-2 min-w-[160px]">% do lote vendido</th>
              </tr>
            </thead>
            <tbody>
              {reposicoes.map((row) => {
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
      )}
    </div>
  );
};
