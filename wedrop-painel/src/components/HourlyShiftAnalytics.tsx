import React, { useMemo, useState } from 'react';
import { Clock, X } from 'lucide-react';
import { ResponsiveContainer, BarChart, Bar, XAxis, YAxis, Tooltip, CartesianGrid, Cell, TooltipProps } from 'recharts';
import { AnalyticsHora, AnalyticsTurno, ProductRecord, ShiftName } from '../types/wedrop';
import { periodIsoRange } from '../utils/dates';
import { formatInt } from '../utils/status';
import { useAnalytics } from '../services/analyticsService';

interface HourlyShiftAnalyticsProps {
  /** Filtros globais do painel (dias de São Paulo, inclusivos). */
  startDate: string;
  endDate: string;
  products: ProductRecord[];
}

const SHIFT_RANGES: Record<ShiftName, string> = {
  Madrugada: '00h–05h',
  Manhã: '06h–11h',
  Tarde: '12h–17h',
  Noite: '18h–23h',
};

const SHIFT_ORDER: ShiftName[] = ['Madrugada', 'Manhã', 'Tarde', 'Noite'];

interface HourRow {
  label: string;
  hora: number;
  unidades: number;
  vendas: number;
  media: number;
}

const percent = (part: number, total: number): number => (total > 0 ? (part / total) * 100 : 0);
const formatPercent = (value: number): string => `${value.toFixed(1).replace('.', ',')}%`;

const HourTooltip = ({ active, payload }: TooltipProps<number, string>) => {
  const row = payload?.[0]?.payload as HourRow | undefined;
  if (!active || !row) return null;
  return (
    <div className="bg-card border border-theme rounded-lg shadow-lg px-3 py-2 text-xs text-theme">
      <div className="font-bold mb-1">{row.label}</div>
      <div>Unidades: {formatInt(row.unidades)}</div>
      <div>Vendas: {formatInt(row.vendas)}</div>
      <div>Média por venda: {row.media.toFixed(1).replace('.', ',')} un.</div>
    </div>
  );
};

export const HourlyShiftAnalytics: React.FC<HourlyShiftAnalyticsProps> = ({ startDate, endDate, products }) => {
  const [search, setSearch] = useState('');
  const [selected, setSelected] = useState<ProductRecord | null>(null);

  const suggestions = useMemo(() => {
    const term = search.trim().toLowerCase();
    if (term.length < 2 || selected) return [];
    return products
      .filter((product) => product.name.toLowerCase().includes(term) || product.product_id.includes(term))
      .slice(0, 8);
  }, [search, products, selected]);

  const period = periodIsoRange(startDate, endDate);
  const { data, isLoading, error } = useAnalytics({
    inicio: period.inicio,
    fim: period.fim,
    productId: selected?.product_id ?? null,
  });

  const shifts: AnalyticsTurno[] = useMemo(
    () => SHIFT_ORDER.map((name, index) => data?.turnos.find((row) => row.turno === name) ?? {
      turno: name,
      ordem: index + 1,
      unidades: 0,
      vendas: 0,
    }),
    [data]
  );
  const shiftUnits = shifts.reduce((sum, row) => sum + row.unidades, 0);

  const hours: HourRow[] = useMemo(() => {
    const source: AnalyticsHora[] = data?.horas ?? [];
    return Array.from({ length: 24 }, (_, hora) => {
      const row = source.find((item) => item.hora === hora);
      const unidades = row?.unidades ?? 0;
      const vendas = row?.vendas ?? 0;
      return {
        label: `${String(hora).padStart(2, '0')}h`,
        hora,
        unidades,
        vendas,
        media: vendas > 0 ? unidades / vendas : 0,
      };
    });
  }, [data]);

  const peakHour = useMemo(() => {
    let best: HourRow | null = null;
    for (const row of hours) {
      if (row.unidades > 0 && (best === null || row.unidades > best.unidades)) best = row;
    }
    return best;
  }, [hours]);

  const resumo = data?.resumo;
  const reconciledUnits = resumo?.unidades_reconciliadas ?? 0;
  const exactUnits = resumo?.unidades_historico ?? 0;
  const exactSales = shifts.reduce((sum, row) => sum + row.vendas, 0);

  return (
    <section className="bg-card p-5 rounded-xl border border-theme shadow-2xs mb-8">
      <div className="flex flex-col lg:flex-row lg:items-start lg:justify-between gap-4 mb-4">
        <div>
          <h2 className="text-base font-bold text-theme flex items-center gap-2">
            <Clock className="w-4 h-4 text-accent" />
            <span>Horários e turnos de venda</span>
          </h2>
          <p className="text-xs text-muted">
            Horário de São Paulo. Usa só vendas com horário exato do histórico do site.
          </p>
        </div>

        <div className="relative w-full lg:w-80">
          {selected ? (
            <div className="flex items-center justify-between gap-2 px-3 py-2 rounded-lg border border-theme bg-card-secondary text-xs">
              <span className="truncate">
                <strong className="text-theme">{selected.name}</strong>
                <span className="text-muted"> · {selected.product_id}</span>
              </span>
              <button
                type="button"
                onClick={() => {
                  setSelected(null);
                  setSearch('');
                }}
                className="text-muted hover:text-theme shrink-0"
                aria-label="Remover filtro de produto"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
          ) : (
            <input
              type="search"
              value={search}
              onChange={(event) => setSearch(event.target.value)}
              placeholder="Filtrar por produto (nome ou ID)"
              className="w-full px-3 py-2 rounded-lg border border-theme bg-card-secondary text-xs text-theme placeholder:text-muted focus:outline-none focus:ring-2 focus:ring-accent/40"
            />
          )}
          {suggestions.length > 0 && (
            <ul className="absolute z-20 mt-1 w-full max-h-64 overflow-y-auto rounded-lg border border-theme bg-card shadow-lg text-xs">
              {suggestions.map((product) => (
                <li key={product.product_id}>
                  <button
                    type="button"
                    onClick={() => {
                      setSelected(product);
                      setSearch('');
                    }}
                    className="w-full text-left px-3 py-2 hover:bg-card-secondary"
                  >
                    <span className="font-semibold text-theme">{product.name}</span>
                    <span className="text-muted"> · {product.product_id}</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>

      {error && (
        <div className="mb-4 p-3 rounded-lg border border-red-300 dark:border-red-900 bg-red-50 dark:bg-red-950/30 text-xs font-semibold text-red-700 dark:text-red-300">
          Não foi possível carregar os horários: {error}
        </div>
      )}

      {/* Turnos */}
      <div className="grid grid-cols-2 xl:grid-cols-4 gap-3 mb-6">
        {shifts.map((row) => {
          const share = percent(row.unidades, shiftUnits);
          return (
            <div key={row.turno} className="bg-card-secondary p-3 rounded-lg border border-theme">
              <div className="flex items-baseline justify-between">
                <span className="text-xs font-bold text-theme">{row.turno}</span>
                <span className="text-[10px] text-muted">{SHIFT_RANGES[row.turno]}</span>
              </div>
              <div className="text-lg font-black text-theme mt-1">
                {formatInt(row.unidades)} <span className="text-xs font-semibold text-muted">un.</span>
              </div>
              <div className="text-[11px] text-muted">
                {formatInt(row.vendas)} vendas · {formatPercent(share)} do total
              </div>
              <div className="mt-2 h-1.5 rounded-full bg-card overflow-hidden">
                <div className="h-full rounded-full bg-accent" style={{ width: `${share}%` }} />
              </div>
            </div>
          );
        })}
      </div>

      {/* Distribuição 00h–23h */}
      <div className="flex items-center justify-between text-[11px] text-muted mb-2">
        <span>
          Total com horário exato: <strong className="text-theme">{formatInt(exactUnits)} un.</strong> em{' '}
          {formatInt(exactSales)} vendas
        </span>
        {peakHour && (
          <span>
            Pico: <strong className="text-theme">{peakHour.label}</strong> ({formatInt(peakHour.unidades)} un.)
          </span>
        )}
      </div>
      <div className="h-72 w-full">
        {isLoading && !data ? (
          <div className="h-full flex items-center justify-center text-xs text-muted">Carregando horários...</div>
        ) : (
          <ResponsiveContainer width="100%" height="100%">
            <BarChart data={hours} margin={{ top: 10, right: 20, left: 0, bottom: 5 }}>
              <CartesianGrid strokeDasharray="3 3" opacity={0.2} />
              <XAxis dataKey="label" tick={{ fontSize: 10 }} interval={1} />
              <YAxis tick={{ fontSize: 11 }} allowDecimals={false} />
              <Tooltip content={HourTooltip} cursor={{ fill: 'rgba(148,163,184,0.12)' }} />
              <Bar dataKey="unidades" name="Unidades" radius={[3, 3, 0, 0]}>
                {hours.map((row) => (
                  <Cell
                    key={row.hora}
                    fill={peakHour && row.hora === peakHour.hora ? 'var(--accent-color)' : '#94a3b8'}
                  />
                ))}
              </Bar>
            </BarChart>
          </ResponsiveContainer>
        )}
      </div>

      {reconciledUnits > 0 && (
        <p className="mt-3 text-[11px] text-muted">
          +{formatInt(reconciledUnits)} unidades contabilizadas no total do período via reconciliação de saldo
          (sem horário exato por limite do site)
        </p>
      )}
    </section>
  );
};
