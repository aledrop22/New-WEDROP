export interface CategoryRecord {
  category_url: string;
  name: string;
  expected_products: number | null;
  mapped_products: number;
  updated_at: string;
}

export interface ProductRecord {
  product_id: string;
  name: string;
  category: string;
  url: string;
  sku: string | null;
  ean: string | null;
  price: string | null;
  previous_price?: string | null;
  availability: string | null;
  stock: string | null;
  total_stock_count: string | null;
  real_balance: string | null;
  is_active: string | null;
  was_active_yesterday?: boolean;
  /** Quando o preço mudou na última coleta que o viu mudar (o preço anterior não é guardado). */
  price_changed_at?: string | null;
  /** Primeira identificação registrada pelo scraper. */
  first_seen_at?: string | null;
  supplier: string | null;
  cnpj: string | null;
  origin_state: string | null;
  ncm: string | null;
  weight: string | null;
  height: string | null;
  width: string | null;
  length: string | null;
  description: string | null;
  number_sales: string | null;
  /** Saldo numérico vindo da API do WeDrop (availableQuantity). */
  available_quantity?: number | null;
  /** Último updatedAt da API: muda a cada venda ou reposição. */
  api_updated_at?: string | null;
  updated_at: string;
}

export type EventKind = 'sale' | 'stock_in' | 'other';

/** 'historico' = hora exata do site; 'reconciliacao_saldo' = recuperada pela diferença de saldo. */
export type EventSource = 'historico' | 'reconciliacao_saldo';

export interface StockEventRecord {
  event_id: string;
  product_id: string;
  movement_type: string;
  event_kind: EventKind;
  quantity: number;
  event_at: string;
  event_at_raw: string;
  nf_key: string | null;
  recorded_at: string;
  source?: EventSource | null;
  scraped_at?: string | null;
}

export interface ProductStockSnapshot {
  observation_id: string;
  product_id: string;
  availability: string | null;
  is_active: string | null;
  stock: string | null;
  real_balance: string | null;
  is_listed: boolean | null;
  observed_at: string;
}

export interface CategorySummary {
  name: string;
  category_url?: string;
  expected_products: number | null;
  mapped_products: number;
  units_sold: number;
  units_restocked: number;
  active_products: number;
  inactive_products: number;
  products_without_status: number;
}

export interface ProductWithActivity extends ProductRecord {
  units_sold: number;
  units_restocked: number;
  status_bucket: 'Ativos' | 'Inativos' | 'Sem status';
}

export interface DailyActivityRow {
  day: string; // YYYY-MM-DD
  dayLabel: string; // DD/MM
  units_sold: number;
  units_restocked: number;
}

export interface TopProductDailyRow {
  product_id: string;
  name: string;
  category: string;
  url: string;
  total_sold: number;
  total_restocked: number;
  daily_sales: Record<string, number>; // dateString -> units
}

export interface DataSourceConfig {
  lastFetchedAt: string | null;
  isConnected: boolean;
  statusMessage: string;
}

// 24H & Day Comparison Models
export interface Product24hStats extends ProductRecord {
  salesToday: number;
  salesYesterday: number;
  salesDiff: number;
  salesPercentChange: number;
  restockToday: number;
  restockYesterday: number;
  isTrending: boolean;
  isReactivated: boolean;
  isOutOfStockNow: boolean;
}

export interface NewProductWithSales extends ProductRecord {
  first_seen_at: string;
  days_since_first_seen: number;
  units_sold_since_first_seen: number;
  last_sale_at: string | null;
  /** Origem da última venda: reconciliação aparece com o selo "Via Saldo". */
  last_sale_source?: EventSource | null;
}

export interface NewProductsData {
  totalAvailable: number;
  products: NewProductWithSales[];
  stockMonitoring: ProductStockMonitoring[];
  soldProducts: number;
  unsoldProducts: number;
  unitsSoldSinceEntry: number;
  missingFirstSeenCount: number;
  recentlyUnavailableCount: number;
  decliningStockCount: number;
  noRecentSalesCount: number;
  stockTrackingReady: boolean;
}

export interface ProductStockMonitoring extends ProductRecord {
  currentStock: number | null;
  previousStock: number | null;
  unitsSoldLast7Days: number;
  lastSaleAt: string | null;
  observedAt: string;
  situation:
    | 'Esgotado com vendas'
    | 'Esgotado sem vendas'
    | 'Saiu do catálogo'
    | 'Reposto'
    | 'Voltou ao catálogo'
    | 'Saldo em queda'
    | 'Sem vendas há 7 dias';
}

export interface Category24hComparison {
  name: string;
  category_url?: string;
  salesToday: number;
  salesYesterday: number;
  salesDiff: number;
  restockToday: number;
  itemsCountToday: number;
  itemsCountYesterday: number;
  itemsDiff: number;
  itemsReason: 'new_products' | 'restock' | 'out_of_stock' | 'stable';
  rank: number;
}

// Themes & Layout
export type ThemeMode = 'light' | 'dark';

export type ThemeId =
  | 'light-wedrop'
  | 'light-emerald'
  | 'light-amber'
  | 'dark-onyx'
  | 'dark-black'
  | 'dark-midnight';

export interface ThemeOption {
  id: ThemeId;
  name: string;
  mode: ThemeMode;
  description: string;
  primaryColor: string;
  badgeBg: string;
}

/** Cor de destaque escolhida pelo usuário; 'tema' usa a cor padrão do tema atual. */
export type AccentId =
  | 'tema'
  | 'vermelho'
  | 'esmeralda'
  | 'ciano'
  | 'azul'
  | 'violeta'
  | 'rosa'
  | 'ambar';

export interface AccentOption {
  id: AccentId;
  name: string;
  color: string;
  hover: string;
}

export type DashboardViewMode =
  | 'decision_24h'
  | 'day_comparison'
  | 'full_catalog'
  | 'new_products';

// Indicadores vindos de /api/analytics (RPCs do Supabase)
export type ShiftName = 'Madrugada' | 'Manhã' | 'Tarde' | 'Noite';

export interface AnalyticsResumo {
  unidades_total: number;
  unidades_historico: number;
  unidades_reconciliadas: number;
  eventos_venda: number;
  eventos_reconciliados: number;
  unidades_repostas: number;
}

export interface AnalyticsHora {
  hora: number; // 0 a 23, horário de São Paulo
  unidades: number;
  vendas: number;
}

export interface AnalyticsTurno {
  turno: ShiftName;
  ordem: number;
  unidades: number;
  vendas: number;
}

export interface AnalyticsReposicao {
  product_id: string;
  produto: string;
  ultima_reposicao: string | null;
  qtd_reposta: number;
  vendido_desde_reposicao: number;
  saldo_atual: number | null;
  percentual_vendido: number;
  alto_giro: boolean;
}

export type RunStatus = 'running' | 'success' | 'partial_error' | 'failed' | 'skipped_locked';

export interface RunHealth {
  id: number;
  started_at: string;
  finished_at: string | null;
  duration_seconds: number | null;
  status: RunStatus;
  total_expected: number;
  total_processed: number;
  total_failed: number;
  total_recovered_on_retry: number;
  total_reconciled_sales_units: number;
  total_restocks_detected: number;
}

export interface SaudeColeta {
  ultima_coleta: RunHealth | null;
  erros_abertos: number;
  produtos_com_erro_aberto: number;
  estouros_24h: number;
  unidades_recuperadas_24h: number;
}

export type ScrapeErrorType =
  | 'scrape_error'
  | 'timeout'
  | 'parse_error'
  | 'window_overflow_reconciled'
  | 'stock_mismatch';

export interface ScrapeErrorRecord {
  id: number;
  run_id: number | null;
  product_id: string | null;
  product_name: string | null;
  error_type: ScrapeErrorType;
  error_message: string | null;
  /** Chaves esperadas: saldo_anterior, saldo_atual, vendas_visiveis, vendas_recuperadas. */
  details_json: Record<string, unknown> | null;
  attempts: number;
  resolved: boolean;
  created_at: string;
  resolved_at: string | null;
}

export interface AnalyticsResponse {
  resumo: AnalyticsResumo;
  horas: AnalyticsHora[];
  turnos: AnalyticsTurno[];
  reposicoes: AnalyticsReposicao[];
  saude: SaudeColeta;
  erros_leitura: ScrapeErrorRecord[];
  vendas_recuperadas: ScrapeErrorRecord[];
  avisos: string[];
  fetched_at: string;
}
