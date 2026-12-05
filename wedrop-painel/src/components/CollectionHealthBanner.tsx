import React from 'react';
import { AlertTriangle, CheckCircle2, Clock } from 'lucide-react';
import { RunStatus, SaudeColeta } from '../types/wedrop';
import { clockLabel, formatEventDateTime } from '../utils/dates';
import { formatInt } from '../utils/status';

interface CollectionHealthBannerProps {
  saude: SaudeColeta | null;
  isLoading: boolean;
  error: string | null;
  onOpenDetails: () => void;
}

const STATUS_LABELS: Record<RunStatus, string> = {
  running: 'Em andamento',
  success: 'Concluída',
  partial_error: 'Concluída com falhas',
  failed: 'Falhou',
  skipped_locked: 'Não iniciou (outra coleta ativa)',
};

const STATUS_CLASSES: Record<RunStatus, string> = {
  running: 'text-blue-700 bg-blue-100/70 dark:text-blue-300 dark:bg-blue-950/40',
  success: 'text-emerald-700 bg-emerald-100/70 dark:text-emerald-300 dark:bg-emerald-950/40',
  partial_error: 'text-amber-800 bg-amber-100/80 dark:text-amber-300 dark:bg-amber-950/40',
  failed: 'text-red-700 bg-red-100/70 dark:text-red-300 dark:bg-red-950/40',
  skipped_locked: 'text-muted bg-card-secondary',
};

const durationMinutes = (seconds: number | null): string =>
  seconds === null ? '—' : `${(seconds / 60).toFixed(1).replace('.', ',')} min`;

/** Frase de alerta: "Atenção: X produtos falharam… | Y produtos estouraram… (+Z unidades…)". */
export function buildAlertMessage(saude: SaudeColeta): string | null {
  const parts: string[] = [];
  const failed = saude.produtos_com_erro_aberto;
  const overflow = saude.estouros_24h;
  const runStart = saude.ultima_coleta?.started_at ? new Date(saude.ultima_coleta.started_at) : null;
  const runTime = runStart && !Number.isNaN(runStart.getTime()) ? clockLabel(runStart) : '—';

  if (failed > 0) {
    parts.push(`${formatInt(failed)} produtos falharam na coleta das ${runTime}`);
  }
  if (overflow > 0) {
    parts.push(
      `${formatInt(overflow)} produtos estouraram o limite de 10 movimentações ` +
        `(+${formatInt(saude.unidades_recuperadas_24h)} unidades recuperadas via saldo)`
    );
  }
  return parts.length ? `Atenção: ${parts.join(' | ')}.` : null;
}

export const CollectionHealthBanner: React.FC<CollectionHealthBannerProps> = ({
  saude,
  isLoading,
  error,
  onOpenDetails,
}) => {
  if (!saude) {
    return (
      <div className="mb-6 p-3 rounded-lg border border-theme bg-card-secondary text-xs text-muted">
        {isLoading ? 'Verificando a última coleta...' : error ? `Indicadores indisponíveis: ${error}` : null}
      </div>
    );
  }

  const run = saude.ultima_coleta;
  const alert = buildAlertMessage(saude);
  const hasAlert = alert !== null;

  return (
    <div className="mb-6 space-y-2">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 p-3 rounded-lg border border-theme bg-card text-xs">
        <span className="flex items-center gap-1.5 font-bold text-theme">
          <Clock className="w-3.5 h-3.5 text-accent" />
          Última coleta
        </span>
        {run ? (
          <>
            <span className="text-theme">{formatEventDateTime(run.started_at)}</span>
            <span className="text-muted">
              Duração <strong className="text-theme">{durationMinutes(run.duration_seconds)}</strong>
            </span>
            <span className="text-muted">
              Lidos <strong className="text-theme">{formatInt(run.total_processed)}</strong>
              {' de '}
              {formatInt(run.total_expected)}
            </span>
            <span className={`px-2 py-0.5 rounded font-bold ${STATUS_CLASSES[run.status]}`}>
              {STATUS_LABELS[run.status]}
            </span>
          </>
        ) : (
          <span className="text-muted">Nenhuma coleta registrada ainda.</span>
        )}
        {!hasAlert && run && (
          <span className="flex items-center gap-1 text-emerald-700 dark:text-emerald-300 font-semibold">
            <CheckCircle2 className="w-3.5 h-3.5" />
            Sem falhas abertas
          </span>
        )}
      </div>

      {hasAlert && (
        <button
          type="button"
          onClick={onOpenDetails}
          className="w-full text-left flex items-start gap-2 p-3 rounded-lg border border-amber-400 dark:border-amber-700 bg-amber-50 dark:bg-amber-950/30 text-xs font-semibold text-amber-900 dark:text-amber-200 hover:bg-amber-100 dark:hover:bg-amber-950/50 transition-colors"
        >
          <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
          <span className="flex-1">{alert}</span>
          <span className="shrink-0 underline underline-offset-2">Ver detalhes</span>
        </button>
      )}
    </div>
  );
};
