/**
 * Indicadores do painel calculados no Supabase (RPCs da migração supabase_migracao_api.sql).
 * GET /api/analytics?inicio=<ISO>&fim=<ISO>&product_id=<opcional>&dias=<opcional, padrão 30>
 * inicio é inclusivo e fim é exclusivo. A chave de serviço fica só no servidor da Vercel.
 * Se uma consulta falhar, as demais são devolvidas e o problema aparece em `avisos`.
 */

const ERROR_WINDOW_DAYS = 7;
const LIST_LIMIT = 500;
const DEFAULT_REPOSITION_DAYS = 30;
const MAX_REPOSITION_DAYS = 365;
const MAX_PRODUCT_ID_LENGTH = 64;
const DAY_MS = 24 * 60 * 60 * 1000;
const SHIFT_NAMES = ['Madrugada', 'Manhã', 'Tarde', 'Noite'] as const;

type Row = Record<string, unknown>;

interface ApiRequest {
  method?: string;
  url?: string;
}

interface ApiResponse {
  status(code: number): ApiResponse;
  json(body: unknown): void;
  setHeader(name: string, value: string): void;
}

interface Connection {
  baseUrl: string;
  apiKey: string;
}

const headersFor = (apiKey: string) => ({
  apikey: apiKey,
  Authorization: `Bearer ${apiKey}`,
  'Content-Type': 'application/json',
});

const num = (value: unknown): number => {
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : 0;
};

const text = (value: unknown): string | null => (typeof value === 'string' && value !== '' ? value : null);

async function callRpc(conn: Connection, name: string, body: Record<string, unknown>): Promise<unknown> {
  const response = await fetch(`${conn.baseUrl}/rest/v1/rpc/${name}`, {
    method: 'POST',
    headers: headersFor(conn.apiKey),
    body: JSON.stringify(body),
  });
  if (!response.ok) {
    const detail = (await response.text()).slice(0, 200);
    throw new Error(`HTTP ${response.status}: ${detail}`);
  }
  return response.json();
}

async function selectRows(conn: Connection, table: string, params: URLSearchParams): Promise<Row[]> {
  const response = await fetch(`${conn.baseUrl}/rest/v1/${table}?${params}`, {
    headers: headersFor(conn.apiKey),
  });
  if (!response.ok) {
    const detail = (await response.text()).slice(0, 200);
    throw new Error(`HTTP ${response.status}: ${detail}`);
  }
  return (await response.json()) as Row[];
}

/** Lida com RPC que devolve tabela (array) ou jsonb (objeto). */
const firstRow = (value: unknown): Row | null => {
  if (Array.isArray(value)) return (value[0] as Row) ?? null;
  if (value && typeof value === 'object') return value as Row;
  return null;
};

function normalizeResumo(value: unknown) {
  const row = firstRow(value) ?? {};
  return {
    unidades_total: num(row.unidades_total),
    unidades_historico: num(row.unidades_historico),
    unidades_reconciliadas: num(row.unidades_reconciliadas),
    eventos_venda: num(row.eventos_venda),
    eventos_reconciliados: num(row.eventos_reconciliados),
    unidades_repostas: num(row.unidades_repostas),
  };
}

/** 24 posições (0 a 23) mesmo quando o banco não devolve a hora. */
function normalizeHoras(value: unknown) {
  const rows = Array.isArray(value) ? (value as Row[]) : [];
  const byHour = new Map<number, Row>();
  for (const row of rows) byHour.set(num(row.hora), row);
  return Array.from({ length: 24 }, (_, hora) => {
    const row = byHour.get(hora);
    return { hora, unidades: num(row?.unidades), vendas: num(row?.vendas) };
  });
}

/** Sempre os quatro turnos, na ordem Madrugada, Manhã, Tarde, Noite. */
function normalizeTurnos(value: unknown) {
  const rows = Array.isArray(value) ? (value as Row[]) : [];
  return SHIFT_NAMES.map((turno, index) => {
    const row = rows.find((item) => item.turno === turno);
    return { turno, ordem: index + 1, unidades: num(row?.unidades), vendas: num(row?.vendas) };
  });
}

function normalizeReposicoes(value: unknown) {
  const rows = Array.isArray(value) ? (value as Row[]) : [];
  return rows.map((row) => ({
    product_id: String(row.product_id ?? ''),
    produto: String(row.produto ?? ''),
    ultima_reposicao: text(row.ultima_reposicao),
    qtd_reposta: num(row.qtd_reposta),
    vendido_desde_reposicao: num(row.vendido_desde_reposicao),
    saldo_atual: row.saldo_atual === null || row.saldo_atual === undefined ? null : num(row.saldo_atual),
    percentual_vendido: num(row.percentual_vendido),
    alto_giro: row.alto_giro === true,
  }));
}

function normalizeSaude(value: unknown) {
  const row = firstRow(value) ?? {};
  const ultima = row.ultima_coleta;
  return {
    ultima_coleta: ultima && typeof ultima === 'object' ? (ultima as Row) : null,
    erros_abertos: num(row.erros_abertos),
    produtos_com_erro_aberto: num(row.produtos_com_erro_aberto),
    estouros_24h: num(row.estouros_24h),
    unidades_recuperadas_24h: num(row.unidades_recuperadas_24h),
  };
}

function normalizeErrors(rows: Row[]) {
  return rows.map((row) => ({
    id: num(row.id),
    run_id: row.run_id === null || row.run_id === undefined ? null : num(row.run_id),
    product_id: text(row.product_id),
    product_name: text(row.product_name),
    error_type: String(row.error_type ?? ''),
    error_message: text(row.error_message),
    details_json: row.details_json && typeof row.details_json === 'object' ? (row.details_json as Row) : null,
    attempts: num(row.attempts),
    resolved: row.resolved === true,
    created_at: String(row.created_at ?? ''),
    resolved_at: text(row.resolved_at),
  }));
}

function parseIsoParam(value: string | null): string | null {
  if (!value) return null;
  return Number.isNaN(Date.parse(value)) ? null : value;
}

export default async function handler(req: ApiRequest, res: ApiResponse) {
  if (req.method && req.method !== 'GET') {
    res.status(405).json({ error: 'Método não permitido.' });
    return;
  }

  const baseUrl = (process.env.SUPABASE_URL || '').trim().replace(/\/+$/, '');
  const apiKey = (process.env.SUPABASE_SERVICE_ROLE_KEY || process.env.SUPABASE_KEY || '').trim();
  if (!baseUrl || !apiKey) {
    res.status(500).json({
      error:
        'Supabase não configurado. Defina SUPABASE_URL e SUPABASE_SERVICE_ROLE_KEY nas variáveis de ambiente da Vercel.',
    });
    return;
  }

  const query = new URL(req.url ?? '/', 'http://localhost').searchParams;
  const inicio = parseIsoParam(query.get('inicio'));
  const fim = parseIsoParam(query.get('fim'));
  if (!inicio || !fim) {
    res.status(400).json({ error: 'Informe inicio e fim em ISO 8601 (fim exclusivo).' });
    return;
  }
  const rawProduct = query.get('product_id')?.trim() || null;
  if (rawProduct && rawProduct.length > MAX_PRODUCT_ID_LENGTH) {
    res.status(400).json({ error: 'product_id inválido.' });
    return;
  }
  const dias = Math.min(
    MAX_REPOSITION_DAYS,
    Math.max(1, Math.trunc(Number(query.get('dias')) || DEFAULT_REPOSITION_DAYS))
  );

  const conn: Connection = { baseUrl, apiKey };
  const productId = rawProduct;
  const avisos: string[] = [];
  const since = new Date(Date.now() - ERROR_WINDOW_DAYS * DAY_MS).toISOString();

  const safe = async <T>(label: string, fallback: T, task: () => Promise<T>): Promise<T> => {
    try {
      return await task();
    } catch (err) {
      const message = err instanceof Error ? err.message : 'erro desconhecido';
      avisos.push(`${label}: ${message}`);
      return fallback;
    }
  };

  // Lista de erros dos últimos 7 dias; `extra` acrescenta os filtros de tipo e de situação.
  const errorList = (extra: Record<string, string>) => {
    const params = new URLSearchParams({
      select: 'id,run_id,product_id,product_name,error_type,error_message,details_json,attempts,resolved,created_at,resolved_at',
      order: 'created_at.desc',
      limit: String(LIST_LIMIT),
      created_at: `gte.${since}`,
      ...extra,
    });
    if (productId) params.set('product_id', `eq.${productId}`);
    return params;
  };

  try {
    const [resumo, horas, turnos, reposicoes, saude, erros, recuperadas] = await Promise.all([
      safe('resumo', normalizeResumo(null), async () =>
        normalizeResumo(await callRpc(conn, 'wedrop_rpc_resumo_vendas', {
          p_inicio: inicio,
          p_fim: fim,
          p_product_id: productId,
        }))
      ),
      safe('horas', normalizeHoras(null), async () =>
        normalizeHoras(await callRpc(conn, 'wedrop_rpc_distribuicao_hora', {
          p_inicio: inicio,
          p_fim: fim,
          p_product_id: productId,
        }))
      ),
      safe('turnos', normalizeTurnos(null), async () =>
        normalizeTurnos(await callRpc(conn, 'wedrop_rpc_turnos', {
          p_inicio: inicio,
          p_fim: fim,
          p_product_id: productId,
        }))
      ),
      safe('reposicoes', [] as ReturnType<typeof normalizeReposicoes>, async () =>
        normalizeReposicoes(await callRpc(conn, 'wedrop_rpc_reposicoes', { p_dias: dias }))
      ),
      safe('saude', normalizeSaude(null), async () =>
        normalizeSaude(await callRpc(conn, 'wedrop_rpc_saude_coleta', {}))
      ),
      safe('erros de leitura', [] as ReturnType<typeof normalizeErrors>, async () =>
        normalizeErrors(
          await selectRows(
            conn,
            'scrape_errors',
            errorList({ resolved: 'eq.false', error_type: 'neq.window_overflow_reconciled' })
          )
        )
      ),
      safe('vendas recuperadas', [] as ReturnType<typeof normalizeErrors>, async () =>
        normalizeErrors(
          await selectRows(conn, 'scrape_errors', errorList({ error_type: 'eq.window_overflow_reconciled' }))
        )
      ),
    ]);

    // Erros abertos: só os que ainda não foram recuperados.
    const openErrors = erros.filter((row) => !row.resolved);

    res.setHeader('Cache-Control', 's-maxage=120, stale-while-revalidate=60');
    res.status(200).json({
      resumo,
      horas,
      turnos,
      reposicoes,
      saude,
      erros_leitura: openErrors,
      vendas_recuperadas: recuperadas,
      avisos,
      fetched_at: new Date().toISOString(),
    });
  } catch (err) {
    const message = err instanceof Error ? err.message : 'Erro desconhecido ao consultar indicadores.';
    res.status(502).json({ error: message });
  }
}
