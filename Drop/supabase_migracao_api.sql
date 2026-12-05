-- Migração: coleta pela API (v3) + reconciliação de saldo + auditoria de coletas.
-- Rode UMA vez no SQL Editor do Supabase, depois de supabase_schema.sql. É idempotente
-- (pode ser executada de novo sem efeito colateral). Não apaga nem renomeia nada.
--
-- Convenções:
--   event_at  = hora real da movimentação (timestamptz, instante absoluto).
--   scraped_at = hora da coleta que trouxe o registro.
--   Dias e horas para o painel são calculados em 'America/Sao_Paulo'.

-- ---------------------------------------------------------------------------
-- 1) Produtos: saldo numérico e carimbo de alteração da API
-- ---------------------------------------------------------------------------
alter table public.wedrop_products add column if not exists available_quantity integer;
alter table public.wedrop_products add column if not exists api_updated_at timestamptz;

-- ---------------------------------------------------------------------------
-- 2) Movimentações: origem do dado e hora da coleta
--    source = 'historico'            -> lida do histórico (hora exata do site)
--    source = 'reconciliacao_saldo'  -> recuperada pela diferença de saldo (sem hora exata)
-- ---------------------------------------------------------------------------
alter table public.wedrop_stock_events add column if not exists source text not null default 'historico';
alter table public.wedrop_stock_events add column if not exists scraped_at timestamptz;

do $$
begin
    if not exists (
        select 1 from pg_constraint
        where conrelid = 'public.wedrop_stock_events'::regclass
          and conname = 'wedrop_stock_events_source_check'
    ) then
        alter table public.wedrop_stock_events
            add constraint wedrop_stock_events_source_check
            check (source in ('historico', 'reconciliacao_saldo'));
    end if;
end $$;

-- event_kind já aceita 'sale', 'stock_in' e 'other' (ajustes de estoque).

-- ---------------------------------------------------------------------------
-- 3) Estado de saldo por produto (base da reconciliação e das reposições)
-- ---------------------------------------------------------------------------
create table if not exists public.product_stock_state (
    product_id text primary key references public.wedrop_products(product_id),
    last_stock integer not null,                 -- saldo na última leitura bem-sucedida
    last_api_updated_at timestamptz,             -- updatedAt da API na última leitura
    last_checked_at timestamptz not null,        -- hora da última leitura bem-sucedida
    last_event_at timestamptz,                   -- movimentação mais recente já gravada
    last_restock_at timestamptz,                 -- última reposição detectada
    last_restock_qty integer,                    -- quantidade da última reposição
    sold_since_restock integer not null default 0,
    is_high_velocity boolean not null default false,  -- estourou a janela de 10 movimentações
    updated_at timestamptz not null default now()
);

create index if not exists product_stock_state_restock_idx
    on public.product_stock_state (last_restock_at desc);

-- ---------------------------------------------------------------------------
-- 4) Auditoria de coletas
-- ---------------------------------------------------------------------------
create table if not exists public.scrape_runs (
    id bigint generated always as identity primary key,
    run_date date not null default (now() at time zone 'America/Sao_Paulo')::date,
    started_at timestamptz not null default now(),
    finished_at timestamptz,
    duration_seconds integer,
    status text not null default 'running'
        check (status in ('running', 'success', 'partial_error', 'failed', 'skipped_locked')),
    total_expected integer not null default 0,
    total_processed integer not null default 0,
    total_failed integer not null default 0,
    total_recovered_on_retry integer not null default 0,
    total_reconciled_sales_units integer not null default 0,
    total_restocks_detected integer not null default 0,
    details_json jsonb
);

create index if not exists scrape_runs_started_idx on public.scrape_runs (started_at desc);

create table if not exists public.scrape_errors (
    id bigint generated always as identity primary key,
    run_id bigint references public.scrape_runs(id) on delete cascade,
    product_id text,
    product_name text,
    error_type text not null
        check (error_type in ('scrape_error', 'timeout', 'parse_error',
                              'window_overflow_reconciled', 'stock_mismatch')),
    error_message text,
    details_json jsonb,
    attempts integer not null default 1,
    resolved boolean not null default false,
    created_at timestamptz not null default now(),
    resolved_at timestamptz
);

create index if not exists scrape_errors_open_idx on public.scrape_errors (resolved, error_type, created_at desc);
create index if not exists scrape_errors_product_idx on public.scrape_errors (product_id, error_type);

-- ---------------------------------------------------------------------------
-- 5) Índices de consulta (hora e turno sempre filtram por event_at)
-- ---------------------------------------------------------------------------
create index if not exists wedrop_stock_events_source_idx
    on public.wedrop_stock_events (source, event_at);

-- ---------------------------------------------------------------------------
-- 6) RPCs para o painel: agregação no banco, sem trafegar linhas
--    Parâmetros de período: p_inicio (inclusivo) e p_fim (exclusivo), timestamptz.
-- ---------------------------------------------------------------------------
create or replace function public.wedrop_rpc_resumo_vendas(
    p_inicio timestamptz,
    p_fim timestamptz,
    p_product_id text default null
)
returns table (
    unidades_total bigint,
    unidades_historico bigint,
    unidades_reconciliadas bigint,
    eventos_venda bigint,
    eventos_reconciliados bigint,
    unidades_repostas bigint
)
language sql stable
as $$
    select
        coalesce(sum(e.quantity) filter (where e.event_kind = 'sale'), 0),
        coalesce(sum(e.quantity) filter (where e.event_kind = 'sale' and e.source = 'historico'), 0),
        coalesce(sum(e.quantity) filter (where e.event_kind = 'sale' and e.source = 'reconciliacao_saldo'), 0),
        count(*) filter (where e.event_kind = 'sale'),
        count(*) filter (where e.event_kind = 'sale' and e.source = 'reconciliacao_saldo'),
        coalesce(sum(e.quantity) filter (where e.event_kind = 'stock_in'), 0)
    from public.wedrop_stock_events e
    where e.event_at >= p_inicio
      and e.event_at < p_fim
      and (p_product_id is null or e.product_id = p_product_id);
$$;

-- Distribuição por hora (0-23, BRT). Só 'historico': reconciliação não tem hora exata.
create or replace function public.wedrop_rpc_distribuicao_hora(
    p_inicio timestamptz,
    p_fim timestamptz,
    p_product_id text default null
)
returns table (hora int, unidades bigint, vendas bigint)
language sql stable
as $$
    select
        extract(hour from e.event_at at time zone 'America/Sao_Paulo')::int as hora,
        sum(e.quantity)::bigint,
        count(*)::bigint
    from public.wedrop_stock_events e
    where e.event_kind = 'sale'
      and e.source = 'historico'
      and e.event_at >= p_inicio
      and e.event_at < p_fim
      and (p_product_id is null or e.product_id = p_product_id)
    group by 1
    order by 1;
$$;

-- Turnos: Madrugada 00-05, Manhã 06-11, Tarde 12-17, Noite 18-23 (BRT). Só 'historico'.
create or replace function public.wedrop_rpc_turnos(
    p_inicio timestamptz,
    p_fim timestamptz,
    p_product_id text default null
)
returns table (turno text, ordem int, unidades bigint, vendas bigint)
language sql stable
as $$
    with horas as (
        select
            extract(hour from e.event_at at time zone 'America/Sao_Paulo')::int as hora,
            e.quantity
        from public.wedrop_stock_events e
        where e.event_kind = 'sale'
          and e.source = 'historico'
          and e.event_at >= p_inicio
          and e.event_at < p_fim
          and (p_product_id is null or e.product_id = p_product_id)
    )
    select
        case when hora between 0 and 5 then 'Madrugada'
             when hora between 6 and 11 then 'Manhã'
             when hora between 12 and 17 then 'Tarde'
             else 'Noite' end as turno,
        case when hora between 0 and 5 then 1
             when hora between 6 and 11 then 2
             when hora between 12 and 17 then 3
             else 4 end as ordem,
        sum(quantity)::bigint,
        count(*)::bigint
    from horas
    group by 1, 2
    order by 2;
$$;

-- Reposições recentes com queima do lote (% vendido desde a reposição).
create or replace function public.wedrop_rpc_reposicoes(p_dias int default 30)
returns table (
    product_id text,
    produto text,
    ultima_reposicao timestamptz,
    qtd_reposta integer,
    vendido_desde_reposicao integer,
    saldo_atual integer,
    percentual_vendido numeric,
    alto_giro boolean
)
language sql stable
as $$
    select
        s.product_id,
        p.name,
        s.last_restock_at,
        s.last_restock_qty,
        s.sold_since_restock,
        s.last_stock,
        least(100, round(s.sold_since_restock::numeric / nullif(s.last_restock_qty, 0) * 100, 1)),
        s.is_high_velocity
    from public.product_stock_state s
    join public.wedrop_products p on p.product_id = s.product_id
    where s.last_restock_at >= now() - make_interval(days => p_dias)
    order by s.last_restock_at desc;
$$;

-- Saúde da última coleta e erros abertos (jsonb para o painel ler em uma chamada).
create or replace function public.wedrop_rpc_saude_coleta()
returns jsonb
language sql stable
as $$
    select jsonb_build_object(
        'ultima_coleta', (select to_jsonb(r) from (
            select id, started_at, finished_at, duration_seconds, status,
                   total_expected, total_processed, total_failed,
                   total_recovered_on_retry, total_reconciled_sales_units,
                   total_restocks_detected
            from public.scrape_runs order by started_at desc limit 1) r),
        'erros_abertos', (select count(*) from public.scrape_errors
                          where resolved = false and error_type <> 'window_overflow_reconciled'),
        'produtos_com_erro_aberto', (select count(distinct product_id) from public.scrape_errors
                          where resolved = false and error_type <> 'window_overflow_reconciled'),
        'estouros_24h', (select count(distinct product_id) from public.scrape_errors
                          where error_type = 'window_overflow_reconciled'
                            and created_at >= now() - interval '24 hours'),
        'unidades_recuperadas_24h', (select coalesce(sum((details_json->>'vendas_recuperadas')::int), 0)
                          from public.scrape_errors
                          where error_type = 'window_overflow_reconciled'
                            and created_at >= now() - interval '24 hours')
    );
$$;

-- ---------------------------------------------------------------------------
-- 7) Acesso: só o service_role (usado pelo scraper e pela função /api do painel)
-- ---------------------------------------------------------------------------
grant all on public.product_stock_state to service_role;
grant all on public.scrape_runs to service_role;
grant all on public.scrape_errors to service_role;
grant usage on all sequences in schema public to service_role;

alter table public.product_stock_state enable row level security;
alter table public.scrape_runs enable row level security;
alter table public.scrape_errors enable row level security;

revoke all on function public.wedrop_rpc_resumo_vendas(timestamptz, timestamptz, text) from public, anon, authenticated;
revoke all on function public.wedrop_rpc_distribuicao_hora(timestamptz, timestamptz, text) from public, anon, authenticated;
revoke all on function public.wedrop_rpc_turnos(timestamptz, timestamptz, text) from public, anon, authenticated;
revoke all on function public.wedrop_rpc_reposicoes(int) from public, anon, authenticated;
revoke all on function public.wedrop_rpc_saude_coleta() from public, anon, authenticated;
grant execute on function public.wedrop_rpc_resumo_vendas(timestamptz, timestamptz, text) to service_role;
grant execute on function public.wedrop_rpc_distribuicao_hora(timestamptz, timestamptz, text) to service_role;
grant execute on function public.wedrop_rpc_turnos(timestamptz, timestamptz, text) to service_role;
grant execute on function public.wedrop_rpc_reposicoes(int) to service_role;
grant execute on function public.wedrop_rpc_saude_coleta() to service_role;
