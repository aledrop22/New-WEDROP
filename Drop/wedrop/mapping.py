"""Coleta completa do catálogo: categorias, listagens, produtos e gravação.

Regras de execução:
- Sempre cria um backup do data.json antes de tocar nele.
- Coleta concluída anteriormente: começa do zero (o data.json é reescrito).
- Coleta interrompida (erro ou queda): retoma sem apagar nada, sem repetir o
  que já está salvo, e completa o que faltou em relação ao site.
- Coleta parcial (--categoria ou --limite): só acrescenta dados e não altera o estado.

Coleta diária incremental (run_incremental): compara a quantidade de cada categoria
com a última coleta. Igual: compara preço e saldo de cada produto com o dia anterior
(saldo mudou: lê o histórico de saldo, onde estão as vendas). Diferente (ou sem
registro anterior): lê a categoria inteira.
"""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from playwright.async_api import BrowserContext, Page, async_playwright

from .config import (
    BACKUP_DIR,
    BATCH_SIZE,
    DATABASE_FILE,
    DEFAULT_WORKERS,
    FAILED_PRODUCTS_FILE,
    PRODUCTS_FILE,
    RUN_STATE_FILE,
    load_environment,
)
from .logs import configure_progress_logging, log_progress
from .scraping.browser import open_browser
from .scraping.catalog import Category, ListedProduct, ListingError, filter_categories, list_categories, read_category_listing
from .scraping.product_page import ProductJob, ProductReader
from .scraping.session import SessionExpiredError, ensure_authenticated
from .storage import products_file
from .storage.failed_products import (
    add_failed_products,
    clear_category_failures,
    get_failed_products_for_category,
)
from .storage.product_status import INACTIVE, effective_status
from .storage.run_state import COMPLETED, IN_PROGRESS, load_run_state, save_run_state
from .storage.sqlite_repository import SalesRepository
from .storage.stock_events import make_stock_snapshot
from .storage.supabase_repository import SupabaseRepository

MAX_RELOGINS_PER_CRAWL = 3


@dataclass(frozen=True)
class DataPaths:
    """Onde ficam os arquivos da coleta. Pode ser trocado para testes em pasta temporária."""

    products_file: Path = PRODUCTS_FILE
    backup_dir: Path = BACKUP_DIR
    state_file: Path = RUN_STATE_FILE
    database_file: Path = DATABASE_FILE
    failed_products_file: Path = FAILED_PRODUCTS_FILE

    @classmethod
    def in_folder(cls, folder: Path) -> DataPaths:
        return cls(
            products_file=folder / "data.json",
            backup_dir=folder / "backups",
            state_file=folder / "estado_coleta.json",
            database_file=folder / "wedrop_monitoramento.db",
            failed_products_file=folder / "produtos_falhados.json",
        )


@dataclass(frozen=True)
class MappingOptions:
    category_filter: str | None = None
    product_limit: int | None = None
    local_only: bool = False
    workers: int = DEFAULT_WORKERS
    ask_for_credentials: bool = True
    is_retry: bool = False  # Indica que é um retry de produtos falhados

    @property
    def is_partial(self) -> bool:
        # Retry de produtos falhados não é considerado parcial
        if self.is_retry:
            return False
        return self.category_filter is not None or self.product_limit is not None


@dataclass
class MappingSummary:
    categories: int = 0
    site_total: int = 0
    saved_total: int = 0
    resumed: bool = False
    partial: bool = False
    shortfall_categories: list[str] = field(default_factory=list)
    failed_ids: list[str] = field(default_factory=list)
    balance_only_categories: list[str] = field(default_factory=list)
    full_categories: list[str] = field(default_factory=list)

    @property
    def is_complete(self) -> bool:
        return not self.partial and not self.shortfall_categories and not self.failed_ids


class SupabaseUploadError(RuntimeError):
    """A coleta local terminou, mas a fila de envio ao Supabase continua pendente."""


class _ProductsJsonFile:
    """data.json da coleta diária. Um produto relido substitui o registro antigo.

    A coleta completa só acrescenta linhas. Aqui o arquivo inteiro é reescrito de
    forma atômica ao fim de cada categoria, porque os registros são trocados.
    """

    def __init__(self, path: Path):
        self._path = path
        self._records: list[products_file.Record] = products_file.read_records(path)
        self._position: dict[str, int] = {
            str(record["product_id"]): index
            for index, record in enumerate(self._records)
            if isinstance(record, dict) and record.get("product_id")
        }

    def by_category(self) -> dict[str, list[dict]]:
        grouped: dict[str, list[dict]] = {}
        for index in self._position.values():
            record = self._records[index]
            grouped.setdefault(str(record.get("category", "")), []).append(record)
        return grouped

    def upsert(self, records: list[dict]) -> None:
        for record in records:
            product_id = str(record["product_id"])
            index = self._position.get(product_id)
            if index is None:
                self._position[product_id] = len(self._records)
                self._records.append(record)
            else:
                self._records[index] = record

    def save(self) -> None:
        products_file.write_records_atomic(self._path, self._records)


class _BatchSink:
    """Grava cada lote localmente e registra o envio remoto para depois da coleta."""

    def __init__(
        self,
        paths: DataPaths,
        repository: SalesRepository,
        supabase: SupabaseRepository | None,
        captured_at: str,
        products_json: _ProductsJsonFile | None = None,
    ):
        self._paths = paths
        self._repository = repository
        self._supabase = supabase
        self._captured_at = captured_at
        self._products_json = products_json
        self._batch: list[dict] = []
        self._snapshot_batch: list[dict] = []

    def add(self, product: dict, is_listed: bool | None = True) -> None:
        self._batch.append(product)
        self._snapshot_batch.append(make_stock_snapshot(product, self._captured_at, is_listed))
        if len(self._batch) >= BATCH_SIZE:
            self.flush()

    def add_snapshot(
        self,
        product: dict,
        is_listed: bool | None = True,
        listing_status: str | None = None,
    ) -> None:
        self._snapshot_batch.append(
            make_stock_snapshot(product, self._captured_at, is_listed, listing_status)
        )
        if len(self._snapshot_batch) >= BATCH_SIZE:
            self.flush()

    def flush(self) -> None:
        if not self._batch and not self._snapshot_batch:
            return
        batch, self._batch = self._batch, []
        snapshots, self._snapshot_batch = self._snapshot_batch, []
        if batch:
            self._repository.save_products(batch, self._captured_at)
            if self._supabase is not None:
                self._repository.enqueue_supabase_products(batch, self._captured_at)
            file_records = [products_file.file_record(product, self._captured_at) for product in batch]
            if self._products_json is None:
                products_file.append_records(self._paths.products_file, file_records)
            else:
                self._products_json.upsert(file_records)
            log_progress(f"Lote de {len(batch)} produtos gravado localmente.")
        if snapshots:
            self._repository.save_stock_snapshots(snapshots)
            if self._supabase is not None:
                self._repository.enqueue_supabase_stock_snapshots(snapshots)


def _sync_supabase_outbox(repository: SalesRepository, supabase: SupabaseRepository) -> None:
    pending = repository.pending_supabase_uploads()
    if not pending:
        log_progress("Nenhum dado pendente para enviar ao Supabase.")
        return

    log_progress(f"Iniciando envio ao Supabase: {len(pending)} lote(s) local(is) pendente(s).")
    try:
        supabase.validate()
        for index, upload in enumerate(pending, 1):
            payload = upload["payload"]
            if upload["kind"] == "products":
                supabase.save_products(payload["products"], payload["captured_at"])
            elif upload["kind"] == "category":
                supabase.save_category(
                    payload["category"],
                    payload["mapped_products"],
                    payload["captured_at"],
                )
            elif upload["kind"] == "stock_snapshots":
                supabase.save_stock_snapshots(payload["snapshots"])
            elif upload["kind"] == "stock_events":
                supabase.save_stock_events(payload["events"])
            else:
                raise RuntimeError(f"Tipo de envio ao Supabase desconhecido: {upload['kind']}")
            repository.remove_supabase_upload(upload["id"])
            log_progress(f"Envio ao Supabase: lote {index}/{len(pending)} concluído.")
        cutoff = (datetime.now().astimezone() - timedelta(days=7)).isoformat(timespec="seconds")
        supabase.delete_stock_snapshots_before(cutoff)
    except Exception as exc:
        remaining = len(repository.pending_supabase_uploads())
        raise SupabaseUploadError(
            f"A coleta local foi preservada, mas o envio ao Supabase falhou "
            f"({remaining} lote(s) permanecem na fila local): {type(exc).__name__}: {exc}"
        ) from exc

    log_progress("Envio local ao Supabase concluído.")


class _ProductCrawler:
    """Lê os produtos com uma página do navegador por worker e entrega cada um ao sink."""

    def __init__(self, readers: list[ProductReader], sink: _BatchSink, relogin, site_total: int = 0, saved_before: int = 0):
        self._readers = readers
        self._sink = sink
        self._relogin = relogin
        self._done = 0
        self._total = 0
        self._unchanged = 0
        self._site_total = site_total
        self._saved_before = saved_before
        self._last_progress_log = 0

    async def crawl(self, jobs: list[ProductJob]) -> list[tuple[ProductJob, Exception]]:
        pending: deque[ProductJob] = deque(jobs)
        self._done, self._total, self._unchanged = 0, len(jobs), 0
        failures: list[tuple[ProductJob, Exception]] = []
        relogins = 0

        if self._site_total > 0:
            log_progress(f"Iniciando leitura de {self._total} produtos (total site: {self._site_total}, já salvos: {self._saved_before})...")

        while pending:
            session_lost = asyncio.Event()
            workers = [
                asyncio.create_task(self._work(reader, pending, failures, session_lost))
                for reader in self._readers
            ]
            try:
                await asyncio.gather(*workers)
            except BaseException:
                for worker in workers:
                    if not worker.done():
                        worker.cancel()
                await asyncio.gather(*workers, return_exceptions=True)
                raise
            if session_lost.is_set():
                relogins += 1
                if relogins > MAX_RELOGINS_PER_CRAWL:
                    raise RuntimeError("A sessão WeDrop expirou repetidamente; a coleta foi interrompida.")
                self._sink.flush()
                log_progress("  Sessão WeDrop expirou; reautenticando e retomando de onde parou...")
                await self._relogin()
        self._sink.flush()
        if self._unchanged:
            log_progress(f"  {self._unchanged} de {self._total} produtos sem mudança; mantidos como estavam.")
        return failures

    def observe(
        self,
        product: dict,
        is_listed: bool | None,
        listing_status: str | None = None,
    ) -> None:
        self._sink.add_snapshot(product, is_listed, listing_status)

    async def _work(
        self,
        reader: ProductReader,
        pending: deque[ProductJob],
        failures: list[tuple[ProductJob, Exception]],
        session_lost: asyncio.Event,
    ) -> None:
        while pending and not session_lost.is_set():
            job = pending.popleft()
            try:
                product = await reader.read(job)
            except SessionExpiredError:
                pending.appendleft(job)
                session_lost.set()
                return
            except Exception as exc:  # um produto com erro não derruba a coleta inteira
                failures.append((job, exc))
                log_progress(f"  ERRO ao ler produto {job.product_id}: {exc}")
                continue
            self._done += 1
            if product is None:
                self._unchanged += 1
                if job.known_record is not None:
                    self._sink.add_snapshot(job.known_record, job.is_listed)
                continue
            product = {
                **product,
                # Mesma hora e contagem do terminal ([222/241]), para analisar o data.json.
                "lido_em": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "leitura_categoria": f"{self._done}/{self._total}",
            }
            self._report(product)
            self._sink.add(product, job.is_listed)

    def _report(self, product: dict) -> None:
        missing = []
        if not product.get("name") or len(product["name"]) < 3:
            missing.append("nome")
        if not product.get("price"):
            missing.append("preço")
        if not product.get("availability"):
            missing.append("disponibilidade")
        if missing:
            log_progress(f"⚠️ Campos vazios: {', '.join(missing)} (ID {product['product_id']})")

        progress_msg = f"[{self._done}/{self._total}]"
        if self._site_total > 0:
            total_saved = self._saved_before + self._done
            progress_msg += f" [Total: {total_saved}/{self._site_total}]"

        log_progress(
            f"{progress_msg} {product.get('name') or 'nome indisponível'} "
            f"(ID {product['product_id']}): {len(product.get('stock_history', []))} movimentações."
        )


async def _read_listing(page: Page, category: Category, summary: MappingSummary) -> dict[str, ListedProduct]:
    """Lista da categoria. Se faltar produto em relação ao site, avisa e registra a divergência."""
    listing = await read_category_listing(page, category)
    if category.count is not None and len(listing) < category.count:
        log_progress(
            f"AVISO: o site informa {category.count} produtos em {category.name}, "
            f"mas a listagem trouxe {len(listing)}."
        )
        summary.shortfall_categories.append(category.name)
    return listing


def _prepare_products_file(paths: DataPaths, options: MappingOptions, state) -> bool:
    """Backup e preparação do data.json. Retorna True quando a coleta retoma uma anterior."""
    backup = products_file.backup_products_file(paths.products_file, paths.backup_dir)
    if backup is not None:
        log_progress(f"Backup de segurança criado: {backup.name}")
    products_file.compress_old_backups(paths.backup_dir)

    resuming = options.is_partial or (state is not None and state.is_in_progress)
    if not resuming:
        products_file.write_records_atomic(paths.products_file, [])
        log_progress("Coleta anterior concluída: data.json será reescrito do zero.")
    elif not options.is_partial:
        # Não restaura produtos de backups: um backup antigo traz dados de dias
        # anteriores e faria produtos parecerem coletados hoje sem nova leitura.
        log_progress("Coleta anterior incompleta: retomando sem repetir produtos já salvos.")
    return resuming


async def run_mapping(
    options: MappingOptions = MappingOptions(),
    paths: DataPaths = DataPaths(),
) -> MappingSummary:
    load_environment()
    configure_progress_logging()
    log_progress("Iniciando coleta completa do catálogo WeDrop.")
    log_progress(f"Destino JSON: {paths.products_file}")

    supabase = None
    if not options.local_only:
        supabase = SupabaseRepository.from_environment()

    state = None if options.is_partial else load_run_state(paths.state_file)
    resuming = _prepare_products_file(paths, options, state)
    summary = MappingSummary(resumed=resuming, partial=options.is_partial)
    if not options.is_partial:
        saved_count = len(products_file.read_product_ids(paths.products_file))
        save_run_state(paths.state_file, IN_PROGRESS, saved_total=saved_count)
        if state and state.site_total > 0:
            log_progress(f"📊 Progresso anterior: {saved_count} de {state.site_total} produtos ({state.progress_percent}%)")

    repository = SalesRepository(paths.database_file)
    captured_at = datetime.now().astimezone().isoformat(timespec="seconds")
    sink = _BatchSink(paths, repository, supabase, captured_at)
    try:
        try:
            async with async_playwright() as playwright:
                browser, context = await open_browser(playwright)
                try:
                    await _map_catalog(context, options, paths, sink, repository, supabase, captured_at, summary)
                finally:
                    await browser.close()
        finally:
            sink.flush()
        _finish(paths, summary)
        if supabase is not None:
            _sync_supabase_outbox(repository, supabase)
    finally:
        repository.close()
        if supabase is not None:
            supabase.close()

    return summary


async def _map_catalog(
    context: BrowserContext,
    options: MappingOptions,
    paths: DataPaths,
    sink: _BatchSink,
    repository: SalesRepository,
    supabase: SupabaseRepository | None,
    captured_at: str,
    summary: MappingSummary,
) -> None:
    pages = [await context.new_page() for _ in range(max(1, options.workers))]
    listing_page = pages[0]

    async def relogin() -> None:
        await ensure_authenticated(listing_page, context, ask_user=options.ask_for_credentials)

    await relogin()
    categories = filter_categories(await list_categories(listing_page), options.category_filter)
    summary.categories = len(categories)
    summary.site_total = sum(category.count or 0 for category in categories)
    log_progress(f"Categorias selecionadas: {len(categories)}; o site informa {summary.site_total} produtos.")

    saved_ids = products_file.read_product_ids(paths.products_file)
    saved_before = len(saved_ids)
    crawler = _ProductCrawler([ProductReader(page) for page in pages], sink, relogin, summary.site_total, saved_before)
    remaining = options.product_limit
    for index, category in enumerate(categories, 1):
        log_progress(f"[{index}/{len(categories)}] Lendo listagem da categoria {category.name}...")
        links = await _read_listing(listing_page, category, summary)
        pending = [
            ProductJob(product_id, item.url, category.name)
            for product_id, item in links.items()
            if product_id not in saved_ids
        ]
        if remaining is not None:
            pending = pending[:remaining]
            remaining -= len(pending)

        repository.save_category(_as_dict(category), len(links), captured_at)
        if supabase is not None:
            repository.enqueue_supabase_category(_as_dict(category), len(links), captured_at)
        log_progress(f"Categoria {category.name}: {len(links)} listados, {len(pending)} a ler.")
        if pending:
            failures = await crawler.crawl(pending)
            summary.failed_ids.extend(job.product_id for job, _ in failures)

        saved_current = len(products_file.read_product_ids(paths.products_file))
        if not options.is_partial:
            save_run_state(paths.state_file, IN_PROGRESS, summary.site_total, saved_current, len(summary.failed_ids), category.name)
            log_progress(f"📊 Progresso: {saved_current} de {summary.site_total} produtos coletados até agora.")

        if remaining == 0:
            break


def _as_dict(category: Category) -> dict:
    return {"name": category.name, "url": category.url, "count": category.count}


def _finish(paths: DataPaths, summary: MappingSummary) -> None:
    summary.saved_total = len(products_file.read_product_ids(paths.products_file))
    if not summary.partial:
        status = COMPLETED if summary.is_complete else IN_PROGRESS
        save_run_state(paths.state_file, status, summary.site_total, summary.saved_total)

    diff = max(summary.site_total - summary.saved_total, 0)
    log_progress(f"📊 STATUS FINAL: {summary.saved_total} de {summary.site_total} produtos coletados ({diff} faltando).")

    if summary.failed_ids:
        log_progress(f"Produtos com erro, retomados na próxima execução: {summary.failed_ids[:20]}")
    log_progress("Mapeamento concluído." if summary.is_complete else "Mapeamento incompleto; execute novamente para retomar.")


async def run_incremental(
    options: MappingOptions = MappingOptions(),
    paths: DataPaths = DataPaths(),
) -> MappingSummary:
    """Coleta diária: lê só o que pode ter mudado desde a última coleta.

    Quantidade igual à da última coleta e produtos já guardados: compara preço e saldo
    com o dia anterior. Sem mudança, nada é gravado; preço mudou, grava o preço; saldo
    mudou, lê o histórico de saldo para registrar as vendas.
    Quantidade diferente, categoria nova ou produtos faltando no data.json: lê a
    categoria inteira. Falha numa leitura rápida também leva à categoria inteira.
    """
    load_environment()
    configure_progress_logging()
    log_progress("Iniciando coleta diária incremental do catálogo WeDrop.")
    log_progress(f"Destino JSON: {paths.products_file}")

    supabase = None
    if not options.local_only:
        supabase = SupabaseRepository.from_environment()

    backup = products_file.backup_products_file(paths.products_file, paths.backup_dir)
    if backup is not None:
        log_progress(f"Backup de segurança criado: {backup.name}")
    products_file.compress_old_backups(paths.backup_dir)

    repository = SalesRepository(paths.database_file)
    captured_at = datetime.now().astimezone().isoformat(timespec="seconds")
    products_json = _ProductsJsonFile(paths.products_file)
    sink = _BatchSink(paths, repository, supabase, captured_at, products_json)
    summary = MappingSummary(partial=options.is_partial)
    try:
        try:
            async with async_playwright() as playwright:
                browser, context = await open_browser(playwright)
                try:
                    await _refresh_catalog(context, options, products_json, sink, repository, supabase, captured_at, summary, paths)
                finally:
                    await browser.close()
        finally:
            sink.flush()
            products_json.save()
        _finish(paths, summary)
        if supabase is not None:
            _sync_supabase_outbox(repository, supabase)
    finally:
        repository.close()
        if supabase is not None:
            supabase.close()

    log_progress(
        f"Resumo: {len(summary.balance_only_categories)} categoria(s) só com preço e saldo; "
        f"{len(summary.full_categories)} lida(s) por inteiro."
    )
    return summary


async def _refresh_catalog(
    context: BrowserContext,
    options: MappingOptions,
    products_json: _ProductsJsonFile,
    sink: _BatchSink,
    repository: SalesRepository,
    supabase: SupabaseRepository | None,
    captured_at: str,
    summary: MappingSummary,
    paths: DataPaths,
) -> None:
    pages = [await context.new_page() for _ in range(max(1, options.workers))]
    listing_page = pages[0]

    async def relogin() -> None:
        await ensure_authenticated(listing_page, context, ask_user=options.ask_for_credentials)

    await relogin()
    categories = await list_categories(listing_page)
    
    # Aplicar filtro de categoria se especificado (para retry de produtos falhados)
    if options.category_filter:
        categories = filter_categories(categories, options.category_filter)
        log_progress(f"Filtrando categoria: {options.category_filter}")
    
    summary.categories = len(categories)
    summary.site_total = sum(category.count or 0 for category in categories)
    log_progress(f"Categorias no site: {len(categories)}; o site informa {summary.site_total} produtos.")

    baselines = repository.category_baselines()
    stored = products_json.by_category()
    saved_before = len(products_file.read_product_ids(paths.products_file))
    crawler = _ProductCrawler([ProductReader(page) for page in pages], sink, relogin, summary.site_total, saved_before)
    for index, category in enumerate(categories, 1):
        try:
            await _refresh_category(
                f"[{index}/{len(categories)}] {category.name}",
                category,
                baselines,
                stored.get(category.name, []),
                listing_page,
                crawler,
                products_json,
                repository,
                supabase,
                captured_at,
                summary,
                paths,
                is_retry=options.is_retry,
            )
        except ListingError as exc:
            # Uma categoria com paginação quebrada não derruba as outras: fica incompleta e é tentada de novo
            log_progress(f"Categoria {category.name} não pôde ser listada ({exc}); seguindo para a próxima.")
            summary.shortfall_categories.append(category.name)
        sink.flush()
        products_json.save()


async def _refresh_category(
    label: str,
    category: Category,
    baselines: dict[str, int | None],
    known: list[dict],
    listing_page: Page,
    crawler: _ProductCrawler,
    products_json: _ProductsJsonFile,
    repository: SalesRepository,
    supabase: SupabaseRepository | None,
    captured_at: str,
    summary: MappingSummary,
    paths: DataPaths,
    is_retry: bool = False,
) -> None:
    # Esgotados (Indisponível) não são relidos: quando voltarem a ter saldo, voltam à
    # listagem, a quantidade da categoria sobe e eles são lidos de novo.
    available = [record for record in known if not _is_sold_out(record)]
    # Compara com todos os produtos guardados (esgotados inclusive): a quantidade do site
    # também conta os esgotados. Comparar só os disponíveis forçava leitura completa todo dia.
    reason = _full_read_reason(category, baselines, len(known))
    
    # Verificar se há produtos que falharam na execução anterior
    failed_products = get_failed_products_for_category(paths.failed_products_file, category.name)
    if failed_products and is_retry:
        log_progress(f"{label}: {len(failed_products)} produto(s) falharam na execução anterior; tentando reler só eles.")
        
        # Criar jobs apenas para os produtos que falharam
        failed_jobs = [
            ProductJob(
                fp.product_id,
                fp.url,
                category.name,
            )
            for fp in failed_products
        ]
        
        failures = await crawler.crawl(failed_jobs)
        
        if not failures:
            # Todos os produtos que falharam foram lidos com sucesso
            log_progress(f"{label}: todos os {len(failed_products)} produtos que falharam foram lidos com sucesso.")
            clear_category_failures(paths.failed_products_file, category.name)
            _save_category(repository, supabase, category, len(available), captured_at)
            summary.balance_only_categories.append(category.name)
            return
        else:
            # Alguns produtos ainda falharam
            still_failed = [(job.product_id, job.url, str(exc)) for job, exc in failures]
            log_progress(f"{label}: {len(still_failed)} produto(s) ainda falharam; serão tentados novamente na próxima execução.")
            add_failed_products(paths.failed_products_file, category.name, still_failed, category.count or 0, len(available))
            summary.failed_ids.extend(job.product_id for job, _ in failures)
            return
    
    if failed_products and not is_retry:
        # Se não é retry, mas há produtos falhados, processar normalmente
        # (o retry automático vai lidar com eles depois)
        pass
    
    if reason is None:
        log_progress(
            f"{label}: {category.count} produtos, sem alteração; comparando preço e saldo de "
            f"{len(available)} com o dia anterior ({len(known) - len(available)} esgotados ignorados)."
        )
        failures = await crawler.crawl([_balance_job(record, category) for record in available])
        if failures:
            # Falha pontual (página que não carregou): relê só esses produtos, não a categoria inteira
            log_progress(f"  {len(failures)} produto(s) não lidos; salvando para próxima execução.")
            failed_tuples = [(job.product_id, job.url, str(exc)) for job, exc in failures]
            add_failed_products(paths.failed_products_file, category.name, failed_tuples, category.count or 0, len(available))
            failures = await crawler.crawl([job for job, _ in failures])
            if failures:
                still_failed = [(job.product_id, job.url, str(exc)) for job, exc in failures]
                add_failed_products(paths.failed_products_file, category.name, still_failed, category.count or 0, len(available))
        if not failures:
            summary.balance_only_categories.append(category.name)
            _save_category(repository, supabase, category, len(available), captured_at)
            return
        summary.failed_ids.extend(job.product_id for job, _ in failures)
        log_progress(
            f"Categoria {category.name} não ficou completa; produtos que falharam serão tentados na próxima execução."
        )
        return

    log_progress(f"{label}: categoria inteira ({reason}).")
    summary.full_categories.append(category.name)
    listing = await _read_listing(listing_page, category, summary)
    listing_complete = category.name not in summary.shortfall_categories
    known_by_id = {str(record["product_id"]): record for record in known}
    # Esgotado com selo Indisponível na listagem não é aberto: a página não traria nada novo.
    # Esgotado com selo Disponível (voltou ao estoque) ou sem selo é lido como os demais.
    skipped = [
        product_id
        for product_id, item in listing.items()
        if product_id in known_by_id and _is_sold_out(known_by_id[product_id]) and item.status == INACTIVE
    ]
    skipped_set = set(skipped)
    for product_id in skipped:
        crawler.observe(
            known_by_id[product_id],
            is_listed=True,
            listing_status=listing[product_id].status,
        )
    listed_jobs = [
        _balance_job(known_by_id[product_id], category)
        if product_id in known_by_id
        else ProductJob(product_id, item.url, category.name)
        for product_id, item in listing.items()
        if product_id not in skipped_set
    ]
    new_count = sum(1 for product_id in listing if product_id not in known_by_id)
    # Produto que acabou de sair da listagem esgotou: a página dele mostra as últimas
    # vendas no histórico e o selo Indisponível. Continua salvo e é lido por inteiro uma
    # vez; quem já estava esgotado não é relido. Esgotado que voltou à listagem é comparado.
    gone = [
        record
        for product_id, record in known_by_id.items()
        if product_id not in listing and not _is_sold_out(record)
    ]
    for record in gone:
        crawler.observe(record, is_listed=False if listing_complete else None)
    log_progress(
        f"Categoria {category.name}: {len(listing)} listados ({new_count} novos, "
        f"{len(skipped)} esgotados pulados pelo selo); "
        f"{len(gone)} acabaram de sair da listagem e serão lidos por inteiro."
    )
    failures = await crawler.crawl(listed_jobs)
    summary.failed_ids.extend(job.product_id for job, _ in failures)
    gone_failures = await crawler.crawl(
        [
            ProductJob(
                str(record["product_id"]),
                str(record.get("url", "")),
                category.name,
                is_listed=False if listing_complete else None,
            )
            for record in gone
        ]
    )
    if gone_failures:
        # A página pode ter sido removida do site; o registro anterior fica como estava.
        log_progress(f"  {len(gone_failures)} produto(s) que saíram da listagem não abriram; mantidos como estavam.")
    
    # Salvar produtos que falharam para próxima execução
    all_failures = failures + gone_failures
    if all_failures:
        failed_tuples = [(job.product_id, job.url, str(exc)) for job, exc in all_failures]
        add_failed_products(paths.failed_products_file, category.name, failed_tuples, category.count or 0, len(listing))
    
    if failures or category.name in summary.shortfall_categories:
        log_progress(f"Categoria {category.name} não ficou completa; produtos que falharam serão tentados na próxima execução.")
        return
    _save_category(repository, supabase, category, len(listing), captured_at)
    # Limpar falhas se categoria completou
    clear_category_failures(paths.failed_products_file, category.name)


def _full_read_reason(category: Category, baselines: dict[str, int | None], stored_count: int) -> str | None:
    """Motivo para ler a categoria inteira; None quando basta ler preço e saldo."""
    if category.count is None:
        return "o site não informou a quantidade de produtos"
    if category.name not in baselines:
        return "categoria ainda não coletada"
    previous = baselines[category.name]
    if previous != category.count:
        return f"quantidade mudou de {previous} para {category.count}"
    if stored_count < category.count:
        return f"o data.json tem {stored_count} de {category.count} produtos disponíveis"
    return None


def _is_sold_out(record: dict) -> bool:
    return effective_status(record.get("is_active"), record.get("availability")) == INACTIVE


def _balance_job(record: dict, category: Category) -> ProductJob:
    # Registro salvo sem status (página lida antes do cabeçalho carregar) é relido por inteiro.
    known = record if effective_status(record.get("is_active"), record.get("availability")) else None
    return ProductJob(str(record["product_id"]), str(record.get("url", "")), category.name, known)


def _save_category(
    repository: SalesRepository,
    supabase: SupabaseRepository | None,
    category: Category,
    mapped_products: int,
    captured_at: str,
) -> None:
    repository.save_category(_as_dict(category), mapped_products, captured_at)
    if supabase is not None:
        repository.enqueue_supabase_category(_as_dict(category), mapped_products, captured_at)
