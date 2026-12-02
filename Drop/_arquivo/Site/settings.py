# Scrapy settings for Site project
BOT_NAME = "Site"

SPIDER_MODULES = ["Site.spiders"]
NEWSPIDER_MODULE = "Site.spiders"

ADDONS = {}

import sys

# TWISTED REACTOR - NECESSÁRIO PARA PLAYWRIGHT
# No Windows, não definimos TWISTED_REACTOR aqui - deixamos o spider configurar o ProactorEventLoop
if sys.platform != "win32":
    TWISTED_REACTOR = "twisted.internet.asyncioreactor.AsyncioSelectorReactor"

USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36"

# Obey robots.txt rules
ROBOTSTXT_OBEY = False

# Concorrência (OTIMIZADO PARA ESTABILIDADE)
CONCURRENT_REQUESTS_PER_DOMAIN = 16  # Reduzido para evitar sobrecarga
CONCURRENT_REQUESTS = 16  # Reduzido para evitar sobrecarga
DOWNLOAD_DELAY = 0.5  # Adicionado delay leve para estabilidade

# Timeouts
DOWNLOAD_TIMEOUT = 60  # Reduzido de 120 para 60 segundos para mais velocidade

# LIMITE PARA TESTES (descomente para testar com poucas páginas)
# CLOSESPIDER_PAGECOUNT = 3  # Parar após 3 páginas de listagem (remova esta linha para full scrape)
# CLOSESPIDER_ITEMCOUNT = 100  # Parar após 100 itens

# Pipelines
ITEM_PIPELINES = {
    'Site.pipelines.SplitStockPipeline': 200,
    'Site.pipelines.WedropCatalogPipeline': 300,
}

FEED_EXPORT_ENCODING = "utf-8"

# Export incremental a cada 20 itens (desativado, usamos JSON Lines contínuo)
# FEED_EXPORT_BATCH_ITEM_COUNT = 20
# --- PLAYWRIGHT ---

DOWNLOAD_HANDLERS = {
    "http": "scrapy_playwright.handler.ScrapyPlaywrightDownloadHandler",
    "https": "scrapy_playwright.handler.ScrapyPlaywrightDownloadHandler",
}

PLAYWRIGHT_BROWSER_TYPE = "chromium"
PLAYWRIGHT_LAUNCH_OPTIONS = {
    "headless": True,
    "args": [
        "--disable-gpu",
        "--no-sandbox",
        "--disable-dev-shm-usage",
        "--disable-blink-features=AutomationControlled",
        "--disable-extensions",
        "--disable-plugins",
        "--disable-sync",
        "--disable-translate",
    ],
}

# Desabilitar subprocessos no Windows para evitar incompatibilidade com AsyncioSelectorReactor
if sys.platform == "win32":
    PLAYWRIGHT_LAUNCH_OPTIONS["handle_sigint"] = False

# Timeouts/playwright (aumentados para estabilidade)
PLAYWRIGHT_DEFAULT_NAVIGATION_TIMEOUT = 60_000  # 60s (aumentado de 30s)
PLAYWRIGHT_BROWSER_LAUNCH_TIMEOUT = 60_000  # 60s (aumentado de 30s)

# Limitar contexts/páginas para aumentar velocidade
PLAYWRIGHT_MAX_CONTEXTS = 8  # Aumentado de 2 para 8 para mais concorrência
PLAYWRIGHT_MAX_PAGES_PER_CONTEXT = 8  # Aumentado de 3 para 8 para mais concorrência

# Função para bloquear recursos desnecessários (Imagens, CSS, Fontes)
def should_abort_request(request):
    return request.resource_type in (
        "image",
        "media",
        "font",
        "stylesheet"
    )

# Diz ao Playwright para usar a função acima
PLAYWRIGHT_ABORT_REQUEST = should_abort_request

LOG_FILE = "log_do_scrapy.txt"

# LOGGING CONFIG
LOG_LEVEL = "INFO"
LOG_FORMAT = "%(asctime)s [%(levelname)s] %(message)s"
LOG_DATEFORMAT = "%Y-%m-%d %H:%M:%S"
