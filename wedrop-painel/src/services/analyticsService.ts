import { useEffect, useState } from 'react';
import { AnalyticsResponse } from '../types/wedrop';

const ANALYTICS_URL = '/api/analytics';

export interface AnalyticsParams {
  /** Início do período em ISO (inclusivo), já no fuso de São Paulo. */
  inicio: string;
  /** Fim do período em ISO (exclusivo). */
  fim: string;
  productId?: string | null;
  dias?: number;
}

/** Busca os indicadores; a chave do Supabase fica só na função da Vercel. */
export async function fetchAnalytics(params: AnalyticsParams, signal?: AbortSignal): Promise<AnalyticsResponse> {
  const query = new URLSearchParams({ inicio: params.inicio, fim: params.fim });
  if (params.productId) query.set('product_id', params.productId);
  if (params.dias) query.set('dias', String(params.dias));

  const response = await fetch(`${ANALYTICS_URL}?${query.toString()}`, { cache: 'no-store', signal });
  const body = await response.json().catch(() => null);
  if (!response.ok) {
    throw new Error(body?.error || `HTTP ${response.status}`);
  }
  if (!body || typeof body !== 'object' || !('resumo' in body)) {
    throw new Error('a função /api/analytics não respondeu com os indicadores (verifique o deploy da Vercel)');
  }
  return body as AnalyticsResponse;
}

export interface AnalyticsState {
  data: AnalyticsResponse | null;
  isLoading: boolean;
  error: string | null;
}

/**
 * Indicadores para o período. Refaz a leitura quando o período, o produto ou `version` mudam;
 * a leitura anterior é cancelada para a resposta antiga não sobrescrever a nova.
 */
export function useAnalytics(params: AnalyticsParams | null, version = 0): AnalyticsState {
  const [state, setState] = useState<AnalyticsState>({ data: null, isLoading: true, error: null });
  const key = params ? JSON.stringify(params) : '';

  useEffect(() => {
    if (!params) {
      setState({ data: null, isLoading: false, error: null });
      return undefined;
    }
    const controller = new AbortController();
    setState((previous) => ({ data: previous.data, isLoading: true, error: null }));
    fetchAnalytics(params, controller.signal)
      .then((data) => setState({ data, isLoading: false, error: null }))
      .catch((err: unknown) => {
        if (controller.signal.aborted) return;
        const message = err instanceof Error ? err.message : 'erro desconhecido';
        setState((previous) => ({ data: previous.data, isLoading: false, error: message }));
      });
    return () => controller.abort();
    // `params` é representado por `key`; o objeto muda a cada render.
  }, [key, version]);

  return state;
}
