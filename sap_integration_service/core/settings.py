"""
Django settings for SAP Integration microservice.
"""
import os
from pathlib import Path

from celery.schedules import schedule as _celery_beat_schedule
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "change-me-in-production")
DEBUG = os.environ.get("DJANGO_DEBUG", "false").lower() in ("1", "true", "yes")

ALLOWED_HOSTS = [
    h.strip()
    for h in os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")
    if h.strip()
]

# Origens para validação de CSRF (Origin / Referer). Em DEBUG, preenche portas comuns do runserver
# se o .env não definir nada — evita 403 em POST (fetch ou formulário) em http://127.0.0.1:8001 etc.
_csrf_trusted_raw = os.environ.get("DJANGO_CSRF_TRUSTED_ORIGINS", "").strip()
CSRF_TRUSTED_ORIGINS = [x.strip() for x in _csrf_trusted_raw.split(",") if x.strip()]
if DEBUG and not CSRF_TRUSTED_ORIGINS:
    _dev_hosts = [
        h
        for h in ALLOWED_HOSTS
        if h and h not in ("*", ".") and not h.startswith(".")
    ]
    _dev_ports = ("8000", "8001", "8002", "8003", "8080")
    for host in _dev_hosts:
        for port in _dev_ports:
            CSRF_TRUSTED_ORIGINS.extend(
                (f"http://{host}:{port}", f"https://{host}:{port}")
            )
        CSRF_TRUSTED_ORIGINS.extend((f"http://{host}", f"https://{host}"))

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "logs.apps.LogsConfig",
    "sap_queue.apps.SapQueueConfig",
    "integrations.apps.IntegrationsConfig",
    "historico_sap.apps.HistoricoSapConfig",
    "integration_bus.apps.IntegrationBusConfig",
    "softdesk_sync.apps.SoftdeskSyncConfig",
    "api.apps.ApiConfig",
    "monitoring.apps.MonitoringConfig",
    "cloud.apps.CloudConfig",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "security.middleware.JWTAuthenticationMiddleware",
]

ROOT_URLCONF = "core.urls"
WSGI_APPLICATION = "core.wsgi.application"
ASGI_APPLICATION = "core.asgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    }
]

FORCE_SCRIPT_NAME = os.environ.get("FORCE_SCRIPT_NAME", "").strip().rstrip("/") or None
_PUBLIC_PREFIX = FORCE_SCRIPT_NAME or ""

STATIC_URL = os.environ.get("STATIC_URL") or (
    f"{_PUBLIC_PREFIX}/static/" if _PUBLIC_PREFIX else "/static/"
)
STATIC_ROOT = Path(os.environ.get("STATIC_ROOT", BASE_DIR / "staticfiles"))

MEDIA_URL = os.environ.get("MEDIA_URL") or (
    f"{_PUBLIC_PREFIX}/media/" if _PUBLIC_PREFIX else "/media/"
)
MEDIA_ROOT = Path(os.environ.get("MEDIA_ROOT", BASE_DIR / "media"))

LOGIN_REDIRECT_URL = f"{_PUBLIC_PREFIX}/admin/" if _PUBLIC_PREFIX else "/admin/"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.environ.get("POSTGRES_DB", "sap_integration"),
        "USER": os.environ.get("POSTGRES_USER", "sap_integration"),
        "PASSWORD": os.environ.get("POSTGRES_PASSWORD", "sap_integration"),
        "HOST": os.environ.get("POSTGRES_HOST", "127.0.0.1"),
        "PORT": os.environ.get("POSTGRES_PORT", "5432"),
        "CONN_MAX_AGE": int(os.environ.get("POSTGRES_CONN_MAX_AGE", "60")),
    }
}

# Banco do Conversys (ambiente-conversys) — leitura da tabela helpdesk_chamado no painel Softdesk
_conversys_db = os.environ.get("CONVERSYS_POSTGRES_DB", "").strip()
if _conversys_db:
    DATABASES["conversys"] = {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": _conversys_db,
        "USER": os.environ.get(
            "CONVERSYS_POSTGRES_USER", os.environ.get("POSTGRES_USER", "postgres")
        ).strip(),
        "PASSWORD": os.environ.get(
            "CONVERSYS_POSTGRES_PASSWORD", os.environ.get("POSTGRES_PASSWORD", "")
        ).strip(),
        "HOST": os.environ.get(
            "CONVERSYS_POSTGRES_HOST", os.environ.get("POSTGRES_HOST", "127.0.0.1")
        ).strip(),
        "PORT": os.environ.get(
            "CONVERSYS_POSTGRES_PORT", os.environ.get("POSTGRES_PORT", "5432")
        ).strip(),
        "CONN_MAX_AGE": int(os.environ.get("POSTGRES_CONN_MAX_AGE", "60")),
    }

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Modelos em ``historico_sap`` usam o banco ``historico_clientes`` (alias ``conversys`` / CONVERSYS_POSTGRES_*).
DATABASE_ROUTERS = ["historico_sap.router.HistoricoClientesRouter"]

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "security.authentication.BearerJWTAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": [
        "rest_framework.permissions.IsAuthenticated",
    ],
    "DEFAULT_RENDERER_CLASSES": [
        "rest_framework.renderers.JSONRenderer",
    ],
    "EXCEPTION_HANDLER": "api.exceptions.custom_exception_handler",
}

# JWT validation (issued by main system)
API_AUTH_REQUIRED = os.environ.get("API_AUTH_REQUIRED", "true").lower() in (
    "1",
    "true",
    "yes",
)
JWT_SECRET_KEY = os.environ.get("JWT_SECRET_KEY", SECRET_KEY)
JWT_ALGORITHM = os.environ.get("JWT_ALGORITHM", "HS256")
JWT_ISSUER = os.environ.get("JWT_ISSUER", "main-system")
_aud = os.environ.get("JWT_AUDIENCE", "").strip()
JWT_AUDIENCE = _aud or None

# Fernet key for SAP password at rest (32 url-safe base64-encoded bytes)
SAP_ENCRYPTION_KEY = os.environ.get("SAP_ENCRYPTION_KEY", "")

# HTTPS para SAP Service Layer (certificado corporativo / cadeia incompleta)
_sap_ca = os.environ.get("SAP_SSL_CA_BUNDLE", "").strip()
SAP_SSL_CA_BUNDLE = _sap_ca or None
_sap_verify_raw = os.environ.get("SAP_SSL_VERIFY", "true").strip().lower()
SAP_SSL_VERIFY = _sap_verify_raw not in ("0", "false", "no", "off")

# Caminho do Service Layer após o host (ex.: b1s/v2 → POST .../b1s/v2/PurchaseInvoices)
SAP_DEFAULT_B1S_PATH = os.getenv("SAP_DEFAULT_B1S_PATH", "b1s/v2").strip().strip("/")

# Celery (optional / future async processing)
CELERY_BROKER_URL = os.environ.get("CELERY_BROKER_URL", "redis://127.0.0.1:6379/0")
CELERY_RESULT_BACKEND = os.environ.get("CELERY_RESULT_BACKEND", CELERY_BROKER_URL)
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TASK_SERIALIZER = "json"
CELERY_RESULT_SERIALIZER = "json"
CELERY_TIMEZONE = TIME_ZONE

CELERY_BEAT_SCHEDULE = {}
if os.environ.get("SOFTDESK_POLL_ENABLED", "false").lower() in ("1", "true", "yes"):
    CELERY_BEAT_SCHEDULE["softdesk-poll-chamados"] = {
        "task": "softdesk.poll_chamados",
        "schedule": float(os.environ.get("SOFTDESK_POLL_INTERVAL_SECONDS", "60")),
    }

# Purchase Invoices: duas tarefas separadas no Beat (busca SAP vs gravação Conversys).
# Ative com PURCHASE_INVOICE_PERIODIC_SYNC_ENABLED=true e rode ``celery -A core beat`` + worker.
# DocEntries com conversys_synced_at não são reimportados no ciclo SAP (filtro OData + cliente).
_pi_periodic = os.environ.get("PURCHASE_INVOICE_PERIODIC_SYNC_ENABLED", "").lower() in (
    "1",
    "true",
    "yes",
)
_pi_interval = max(15.0, float(os.environ.get("PURCHASE_INVOICE_PERIODIC_INTERVAL_SECONDS", "60")))
if _pi_periodic:
    CELERY_BEAT_SCHEDULE["purchase-invoices-fetch-sap"] = {
        "task": "integrations.purchase_invoices_fetch_sap",
        "schedule": _celery_beat_schedule(_pi_interval),
    }
    CELERY_BEAT_SCHEDULE["purchase-invoices-push-conversys"] = {
        "task": "integrations.purchase_invoices_push_conversys",
        "schedule": _celery_beat_schedule(_pi_interval),
    }

# Últimos chamados Softdesk (RetornaUltimosChamadosCliente) → dossiê → Conversys. Exige worker + beat.
_ultimos_chamados = os.environ.get("SOFTDESK_ULTIMOS_CHAMADOS_ENABLED", "true").lower() in ("1", "true", "yes")
_ultimos_interval = max(30.0, float(os.environ.get("SOFTDESK_ULTIMOS_INTERVAL_SECONDS", "60")))
if _ultimos_chamados:
    CELERY_BEAT_SCHEDULE["softdesk-sync-ultimos-chamados"] = {
        "task": "softdesk.sync_ultimos_chamados_cliente",
        "schedule": _celery_beat_schedule(_ultimos_interval),
    }

# Cache: LocMem default; set REDIS_CACHE_URL for multi-worker rate limiting + dedup visibility
_redis_cache = os.environ.get("REDIS_CACHE_URL", "").strip()
if _redis_cache.startswith("redis://"):
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.redis.RedisCache",
            "LOCATION": _redis_cache,
        }
    }
else:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "LOCATION": "sap-integration-default",
        }
    }

# Softdesk REST (polling / fake webhook)
# Se SOFTDESK_BASE_URL não vier no .env, usa o mesmo host do dossiê (Soft4 / conversys).
SOFTDESK_DOSSIE_BASE_URL = os.environ.get(
    "SOFTDESK_DOSSIE_BASE_URL", "https://conversys.soft4.com.br"
).strip().rstrip("/")
SOFTDESK_BASE_URL = os.environ.get("SOFTDESK_BASE_URL", "").strip().rstrip("/") or SOFTDESK_DOSSIE_BASE_URL
SOFTDESK_DEFAULT_CLIENTE_ID = os.environ.get("SOFTDESK_DEFAULT_CLIENTE_ID", "").strip()
SOFTDESK_API_TOKEN = os.environ.get("SOFTDESK_API_TOKEN", "").strip()
SOFTDESK_API_KEY = os.environ.get("SOFTDESK_API_KEY", "").strip()
# Opcional: hash só para listagem; senão reutiliza SOFTDESK_DOSSIE_HASH_API no client.
SOFTDESK_LIST_HASH_API = os.environ.get("SOFTDESK_LIST_HASH_API", "").strip()
# Soft4 / conversys costuma expor rotas em api/api.php/... (o dossiê usa api/api.php/chamado).
SOFTDESK_CHAMADOS_PATH = os.environ.get("SOFTDESK_CHAMADOS_PATH", "api/api.php/chamados").strip()
SOFTDESK_HTTP_TIMEOUT_SECONDS = float(os.environ.get("SOFTDESK_HTTP_TIMEOUT_SECONDS", "5"))
SOFTDESK_MAX_REQUESTS_PER_MINUTE = int(os.environ.get("SOFTDESK_MAX_REQUESTS_PER_MINUTE", "60"))
SOFTDESK_RL_CACHE_PREFIX = os.environ.get("SOFTDESK_RL_CACHE_PREFIX", "softdesk:rl")
SOFTDESK_PAGE_SIZE = int(os.environ.get("SOFTDESK_PAGE_SIZE", "50"))
SOFTDESK_MAX_PAGES_PER_RUN = int(os.environ.get("SOFTDESK_MAX_PAGES_PER_RUN", "50"))
SOFTDESK_FIRST_PAGE = int(os.environ.get("SOFTDESK_FIRST_PAGE", "1"))
SOFTDESK_AUTO_INCREMENT_PAGE = os.environ.get("SOFTDESK_AUTO_INCREMENT_PAGE", "true").lower() in (
    "1",
    "true",
    "yes",
)
SOFTDESK_PAGE_QUERY_PARAM = os.environ.get("SOFTDESK_PAGE_QUERY_PARAM", "page")
SOFTDESK_PAGE_SIZE_QUERY_PARAM = os.environ.get("SOFTDESK_PAGE_SIZE_QUERY_PARAM", "page_size")
SOFTDESK_UPDATED_SINCE_QUERY_PARAM = os.environ.get(
    "SOFTDESK_UPDATED_SINCE_QUERY_PARAM", "updated_since"
)
SOFTDESK_LIST_ITEMS_KEY = os.environ.get("SOFTDESK_LIST_ITEMS_KEY", "results")
SOFTDESK_LIST_ITEMS_ALT_KEY = os.environ.get("SOFTDESK_LIST_ITEMS_ALT_KEY", "items")
SOFTDESK_NEXT_URL_KEY = os.environ.get("SOFTDESK_NEXT_URL_KEY", "next")
SOFTDESK_META_KEY = os.environ.get("SOFTDESK_META_KEY", "meta")
SOFTDESK_NEXT_PAGE_JSON_PATH = os.environ.get("SOFTDESK_NEXT_PAGE_JSON_PATH", "")
SOFTDESK_CHAMADO_ID_FIELD = os.environ.get("SOFTDESK_CHAMADO_ID_FIELD", "id")
SOFTDESK_CHAMADO_UPDATED_AT_FIELD = os.environ.get("SOFTDESK_CHAMADO_UPDATED_AT_FIELD", "updated_at")
# Sync UI: filter list rows (field names from Softdesk chamado JSON)
SOFTDESK_CHAMADO_CODIGO_HELPDESK_FIELD = os.environ.get(
    "SOFTDESK_CHAMADO_CODIGO_HELPDESK_FIELD", "codigo_helpdesk_api"
).strip()
# Coluna física em ``helpdesk_chamado`` (Django FK costuma ser ``status_id``).
SOFTDESK_CHAMADO_STATUS_FIELD = os.environ.get("SOFTDESK_CHAMADO_STATUS_FIELD", "status_id").strip()
# Conversys usa status ``FECHADO``; comparação é case-insensitive (valor textual se a coluna for texto).
SOFTDESK_CHAMADO_FECHADO_VALUES = os.environ.get("SOFTDESK_CHAMADO_FECHADO_VALUES", "fechado,FECHADO").strip()
# Quando o status for id numérico (``status_id``): ids a excluir da lista (ex.: ``3,5``).
SOFTDESK_CHAMADO_FECHADO_STATUS_IDS = os.environ.get("SOFTDESK_CHAMADO_FECHADO_STATUS_IDS", "").strip()
SOFTDESK_CHAMADO_TITLE_FIELDS = os.environ.get(
    "SOFTDESK_CHAMADO_TITLE_FIELDS", "titulo,assunto,descricao_resumida,subject"
).strip()
SOFTDESK_SYNC_UI_MAX_PAGES = int(os.environ.get("SOFTDESK_SYNC_UI_MAX_PAGES", "50"))
# Painel Softdesk: ciclo automático (dossiê + banco) para todas as linhas da tabela.
SOFTDESK_SYNC_UI_AUTO_INTERVAL_SECONDS = int(os.environ.get("SOFTDESK_SYNC_UI_AUTO_INTERVAL_SECONDS", "60"))
SOFTDESK_SYNC_UI_AUTO_FIRST_DELAY_SECONDS = int(os.environ.get("SOFTDESK_SYNC_UI_AUTO_FIRST_DELAY_SECONDS", "3"))
SOFTDESK_SYNC_UI_AUTO_ENABLED = os.environ.get("SOFTDESK_SYNC_UI_AUTO_ENABLED", "false").lower() in (
    "1",
    "true",
    "yes",
)
SOFTDESK_SYNC_UI_BATCH_MAX = int(os.environ.get("SOFTDESK_SYNC_UI_BATCH_MAX", "200"))
SOFTDESK_SYNC_UI_INTER_DOSSIE_DELAY_MS = int(os.environ.get("SOFTDESK_SYNC_UI_INTER_DOSSIE_DELAY_MS", "200"))
# Dossie (RetornaDossie) — SOFTDESK_DOSSIE_BASE_URL definido acima junto ao fallback de SOFTDESK_BASE_URL
SOFTDESK_DOSSIE_PATH = os.environ.get("SOFTDESK_DOSSIE_PATH", "api/api.php/chamado").strip()
SOFTDESK_DOSSIE_FLAG_PARAM = os.environ.get("SOFTDESK_DOSSIE_FLAG_PARAM", "RetornaDossie").strip()
SOFTDESK_DOSSIE_CHAMADO_PARAM = os.environ.get("SOFTDESK_DOSSIE_CHAMADO_PARAM", "chamado").strip()
SOFTDESK_DOSSIE_TIMEOUT_SECONDS = float(os.environ.get("SOFTDESK_DOSSIE_TIMEOUT_SECONDS", "30"))
# Autenticação da API dossiê (Soft4): header hash-api (mesmo valor do Postman)
SOFTDESK_DOSSIE_HASH_API = os.environ.get("SOFTDESK_DOSSIE_HASH_API", "").strip()
SOFTDESK_DOSSIE_BEARER_TOKEN = os.environ.get("SOFTDESK_DOSSIE_BEARER_TOKEN", "").strip()
# RetornaUltimosChamadosCliente — parâmetro ``cliente`` na API Softdesk (ex.: 152).
SOFTDESK_ULTIMOS_CHAMADOS_ENABLED = os.environ.get("SOFTDESK_ULTIMOS_CHAMADOS_ENABLED", "true").lower() in (
    "1",
    "true",
    "yes",
)
SOFTDESK_ULTIMOS_INTERVAL_SECONDS = float(os.environ.get("SOFTDESK_ULTIMOS_INTERVAL_SECONDS", "60"))
SOFTDESK_ULTIMOS_CLIENTE_CODIGO = int(os.environ.get("SOFTDESK_ULTIMOS_CLIENTE_CODIGO", "152") or "152")
_ultimos_chd = (os.environ.get("SOFTDESK_ULTIMOS_CLIENTE_HELPDESK_ID") or "").strip()
SOFTDESK_ULTIMOS_CLIENTE_HELPDESK_ID = int(_ultimos_chd) if _ultimos_chd.isdigit() else None
SOFTDESK_ULTIMOS_INTER_DOSSIE_DELAY_MS = int(os.environ.get("SOFTDESK_ULTIMOS_INTER_DOSSIE_DELAY_MS", "200"))

# API de chamados do backend Conversys (C:\projetos\ambiente-conversys\historico_clientes_backend)
# Ex.: CONVERSYS_API_BASE_URL=http://127.0.0.1:8000  — sem /api no final; rota padrão api/helpdesk/chamados/
# CONVERSYS_API_JWT = access token SimpleJWT (mesmo Bearer do front após login).
CONVERSYS_API_BASE_URL = os.environ.get("CONVERSYS_API_BASE_URL", "").strip().rstrip("/")
CONVERSYS_API_JWT = os.environ.get("CONVERSYS_API_JWT", "").strip()
CONVERSYS_HELPDESK_CHAMADOS_PATH = os.environ.get(
    "CONVERSYS_HELPDESK_CHAMADOS_PATH", "api/helpdesk/chamados"
).strip()
CONVERSYS_API_TIMEOUT_SECONDS = float(os.environ.get("CONVERSYS_API_TIMEOUT_SECONDS", "30"))
# NF entrada (SAP) → PostgreSQL ``conversys`` (OData escalares × ``pg_attribute``).
# Gravação: PK ``id``; localiza linha por DocEntry (+ tenant se CONVERSYS_NF_ENTRADA_TENANT_COLUMN existir na tabela); UPDATE por id ou INSERT.
CONVERSYS_NF_ENTRADA_TABLE = os.environ.get("CONVERSYS_NF_ENTRADA_TABLE", "").strip()
CONVERSYS_NF_ENTRADA_TABLE_SCHEMA = os.environ.get("CONVERSYS_NF_ENTRADA_TABLE_SCHEMA", "").strip()
CONVERSYS_NF_ENTRADA_TENANT_COLUMN = os.environ.get(
    "CONVERSYS_NF_ENTRADA_TENANT_COLUMN", "company_id"
).strip()
CONVERSYS_NF_ENTRADA_DOC_ENTRY_COLUMN = os.environ.get("CONVERSYS_NF_ENTRADA_DOC_ENTRY_COLUMN", "DocEntry").strip()
# Tabela Django padrão do model helpdesk.Chamado
CONVERSYS_CHAMADOS_TABLE = os.environ.get("CONVERSYS_CHAMADOS_TABLE", "helpdesk_chamado").strip()
CONVERSYS_CHAMADO_HISTORICO_TABLE = os.environ.get(
    "CONVERSYS_CHAMADO_HISTORICO_TABLE", "helpdesk_chamadohistorico"
).strip()
# Tabela de status (codigo_integracao ↔ id) — ex.: helpdesk_statuschamadoconfig ou statuschamadoconfig
CONVERSYS_STATUS_CHAMADO_CONFIG_TABLE = os.environ.get(
    "CONVERSYS_STATUS_CHAMADO_CONFIG_TABLE", "helpdesk_statuschamadoconfig"
).strip()
CONVERSYS_CHAMADOS_QUERY_LIMIT = int(os.environ.get("CONVERSYS_CHAMADOS_QUERY_LIMIT", "2000"))
# Inserção em ``helpdesk_chamado`` quando não existir linha com o ``codigo_helpdesk_api`` do dossiê.
# ``DOSSIE_SYNC_DEFAULT_SOLICITANTE_ID`` = PK do usuário (tabela ``auth_user`` no Conversys).
DOSSIE_SYNC_CREATE_CHAMADO = os.environ.get("DOSSIE_SYNC_CREATE_CHAMADO", "true").lower() in ("1", "true", "yes")
_dossie_sol = (os.environ.get("DOSSIE_SYNC_DEFAULT_SOLICITANTE_ID") or "").strip()
DOSSIE_SYNC_DEFAULT_SOLICITANTE_ID = int(_dossie_sol) if _dossie_sol.isdigit() else None
DOSSIE_SYNC_DEFAULT_STATUS_ID = int(os.environ.get("DOSSIE_SYNC_DEFAULT_STATUS_ID", "1"))
DOSSIE_SYNC_DEFAULT_PRIORIDADE = (os.environ.get("DOSSIE_SYNC_DEFAULT_PRIORIDADE", "MEDIA") or "MEDIA").strip()[:20]
DOSSIE_SYNC_DEFAULT_SLA_HORAS = int(os.environ.get("DOSSIE_SYNC_DEFAULT_SLA_HORAS", "48"))
# Valor gravado em ``helpdesk_chamado.email_externo_id`` no INSERT (Conversys exige NOT NULL em alguns bancos).
# Vazio = sintético ``softdesk-dossie:{codigo_helpdesk_api}`` (até 512 caracteres).
DOSSIE_SYNC_EMAIL_EXTERNO_ID = (os.environ.get("DOSSIE_SYNC_EMAIL_EXTERNO_ID") or "").strip()[:512]
# Texto gravado em ``email_registro_json`` no INSERT (NOT NULL em alguns bancos). Vazio → ``{}``.
DOSSIE_SYNC_EMAIL_REGISTRO_JSON = (os.environ.get("DOSSIE_SYNC_EMAIL_REGISTRO_JSON") or "").strip()
# Coluna FK do cliente helpdesk em ``helpdesk_chamado`` (Django: ``cliente_helpdesk_id``).
DOSSIE_SYNC_CLIENTE_HELPDESK_ID_COLUMN = os.environ.get(
    "DOSSIE_SYNC_CLIENTE_HELPDESK_ID_COLUMN", "cliente_helpdesk_id"
).strip()
# Validação de FK: tabela do catálogo ClienteHelpdesk. Vazio = não verifica existência do id.
CONVERSYS_CLIENTE_HELPDESK_TABLE = os.environ.get(
    "CONVERSYS_CLIENTE_HELPDESK_TABLE", "helpdesk_clientehelpdesk"
).strip()
CONVERSYS_FILIAL_TABLE = os.environ.get("CONVERSYS_FILIAL_TABLE", "helpdesk_filial").strip()
CONVERSYS_SUBCLIENTE_TABLE = os.environ.get(
    "CONVERSYS_SUBCLIENTE_TABLE", "clientes_subcliente"
).strip()
DOSSIE_SYNC_FILIAL_SUBCLIENTE_ENABLED = os.environ.get(
    "DOSSIE_SYNC_FILIAL_SUBCLIENTE_ENABLED", "true"
).lower() in ("1", "true", "yes")
DOSSIE_SYNC_PARSE_TITULO_FILIAL = os.environ.get(
    "DOSSIE_SYNC_PARSE_TITULO_FILIAL", "true"
).lower() in ("1", "true", "yes")
CONVERSYS_ATIVIDADE_TABLE = os.environ.get(
    "CONVERSYS_ATIVIDADE_TABLE", "helpdesk_atividadechamado"
).strip()
CONVERSYS_ATENDENTE_TABLE = os.environ.get("CONVERSYS_ATENDENTE_TABLE", "helpdesk_atendente").strip()
CONVERSYS_USER_TABLE = os.environ.get("CONVERSYS_USER_TABLE", "auth_user").strip()
# Mapeamento UsuarioSap.raw_json → tabela CONVERSYS_USER_TABLE (upsert em ``integrations.users_conversys_sync``).
CONVERSYS_USER_COL_USERNAME = os.environ.get("CONVERSYS_USER_COL_USERNAME", "username").strip()
CONVERSYS_USER_COL_FIRST_NAME = os.environ.get("CONVERSYS_USER_COL_FIRST_NAME", "firstname").strip()
CONVERSYS_USER_COL_EMAIL = os.environ.get("CONVERSYS_USER_COL_EMAIL", "email_address").strip()
# Colunas na tabela CONVERSYS_USERPROFILE_TABLE (não na tabela de usuário).
CONVERSYS_USER_COL_DEPT_SAP = os.environ.get(
    "CONVERSYS_USER_COL_DEPT_SAP", "codigo_departamento_sap"
).strip()
CONVERSYS_USER_COL_SAP_INTERNAL = os.environ.get(
    "CONVERSYS_USER_COL_SAP_INTERNAL", "codigo_usuario_sap"
).strip()
# UserProfile: ID do usuário no Softdesk (ex.: vindo de ``/api/api.php/usuario``).
CONVERSYS_USER_COL_SOFTDESK_ID = os.environ.get(
    "CONVERSYS_USER_COL_SOFTDESK_ID", "codigo_usuario_softdesk"
).strip()
# Coluna no UserProfile usada para localizar o registro a partir do JSON da API de usuários do Softdesk.
CONVERSYS_USER_COL_SOFTDESK_MATCH = os.environ.get(
    "CONVERSYS_USER_COL_SOFTDESK_MATCH", CONVERSYS_USER_COL_SAP_INTERNAL
).strip()
CONVERSYS_USER_PK_COLUMN = os.environ.get("CONVERSYS_USER_PK_COLUMN", "id").strip()
# Schema PostgreSQL opcional (quando a tabela não está no ``search_path`` / não é ``public``).
CONVERSYS_USER_TABLE_SCHEMA = os.environ.get("CONVERSYS_USER_TABLE_SCHEMA", "").strip()
# Perfil: ``codigo_departamento_sap`` / ``codigo_usuario_sap`` (mapeamento Department / InternalKey do SAP).
CONVERSYS_USERPROFILE_TABLE = os.environ.get("CONVERSYS_USERPROFILE_TABLE", "userprofiles").strip()
CONVERSYS_USERPROFILE_TABLE_SCHEMA = os.environ.get("CONVERSYS_USERPROFILE_TABLE_SCHEMA", "").strip()
# Ligação perfil ↔ usuário: ``fk`` = coluna separada (ex. user_id); ``shared_pk`` = mesmo ``id`` nas duas tabelas.
# ``auto``: usa FK se existir no banco; senão usa PK compartilhada se ``id`` existir em userprofiles.
CONVERSYS_USERPROFILE_LINK_MODE = os.environ.get("CONVERSYS_USERPROFILE_LINK_MODE", "auto").strip().lower()
# Coluna FK em userprofiles (só usada em modo ``fk``).
CONVERSYS_USERPROFILE_USER_FK_COLUMN = os.environ.get(
    "CONVERSYS_USERPROFILE_USER_FK_COLUMN", "user_id"
).strip()
# Softdesk usuários (GET /api/api.php/usuario): sincroniza ID para ``userprofiles``.
SOFTDESK_USUARIOS_PATH = os.environ.get("SOFTDESK_USUARIOS_PATH", "api/api.php/usuario").strip()
SOFTDESK_USUARIOS_PAGE_SIZE = int(os.environ.get("SOFTDESK_USUARIOS_PAGE_SIZE", str(SOFTDESK_PAGE_SIZE)))
SOFTDESK_USUARIOS_MAX_PAGES_PER_RUN = int(
    os.environ.get("SOFTDESK_USUARIOS_MAX_PAGES_PER_RUN", str(SOFTDESK_MAX_PAGES_PER_RUN))
)
# Nome do parâmetro de filtro de tenant na API de usuários Soft4.
SOFTDESK_USUARIOS_COMPANY_PARAM = os.environ.get("SOFTDESK_USUARIOS_COMPANY_PARAM", "cliente").strip()
# Campos do JSON de usuários Softdesk:
# - SOFTDESK_USUARIO_ID_FIELDS: campo(s) com ID do usuário Softdesk.
# - SOFTDESK_USUARIO_MATCH_FIELDS: campo(s) que correspondem ao campo
#   ``CONVERSYS_USER_COL_SOFTDESK_MATCH`` no UserProfile.
SOFTDESK_USUARIO_ID_FIELDS = os.environ.get(
    "SOFTDESK_USUARIO_ID_FIELDS",
    "id,id_usuario,codigo_usuario_softdesk,codigo_usuario,codigo",
).strip()
SOFTDESK_USUARIO_MATCH_FIELDS = os.environ.get(
    "SOFTDESK_USUARIO_MATCH_FIELDS",
    "codigo_usuario_sap,codigo_usuario,internal_key,InternalKey,user_code,UserCode,username,login,email,eMail",
).strip()
# Integração por e-mail: campos possíveis no JSON de usuários Softdesk.
SOFTDESK_USUARIO_EMAIL_FIELDS = os.environ.get(
    "SOFTDESK_USUARIO_EMAIL_FIELDS",
    "email,eMail,Email,email_address",
).strip()
# Campo(s) ``codigo`` no JSON = id Softdesk → gravado em ``user_profiles.id_softdesk``.
SOFTDESK_USUARIO_SOFTDESK_CODE_FIELDS = os.environ.get(
    "SOFTDESK_USUARIO_SOFTDESK_CODE_FIELDS",
    "codigo,Código,código,Codigo,code",
).strip()
# Campo(s) ``codigo_integracao`` no JSON = ``user_profiles.user_id``.
SOFTDESK_USUARIO_INTEGRATION_CODE_FIELDS = os.environ.get(
    "SOFTDESK_USUARIO_INTEGRATION_CODE_FIELDS",
    "codigo_integracao,codigoIntegracao,codigointegracao,integracao_codigo,integration_code",
).strip()
# Coluna de tenant/cliente no userprofile para limitar updates na integração por e-mail.
CONVERSYS_USERPROFILE_CLIENT_CODE_COLUMN = os.environ.get(
    "CONVERSYS_USERPROFILE_CLIENT_CODE_COLUMN", "company_id"
).strip()
# Integração Softdesk → Conversys (botão "Integração conversys"): só ``user_profiles``.
CONVERSYS_SOFTDESK_USERPROFILE_TABLE = os.environ.get(
    "CONVERSYS_SOFTDESK_USERPROFILE_TABLE", "user_profiles"
).strip()
CONVERSYS_SOFTDESK_USERPROFILE_TABLE_SCHEMA = os.environ.get(
    "CONVERSYS_SOFTDESK_USERPROFILE_TABLE_SCHEMA", ""
).strip()
CONVERSYS_SOFTDESK_USERPROFILE_SOFTDESK_ID_COLUMN = os.environ.get(
    "CONVERSYS_SOFTDESK_USERPROFILE_SOFTDESK_ID_COLUMN", "id_softdesk"
).strip()
CONVERSYS_SOFTDESK_USERPROFILE_USER_ID_COLUMN = os.environ.get(
    "CONVERSYS_SOFTDESK_USERPROFILE_USER_ID_COLUMN", "user_id"
).strip()
# Coluna em ``user_profiles`` onde entra o ``id`` do usuário em ``auth_user``/``users`` após cruzar e-mail com a import Django.
# Vazio = usa ``CONVERSYS_SOFTDESK_USERPROFILE_USER_ID_COLUMN`` (ex.: ``user_id``). Use ``id`` só se o perfil compartilhar PK com o usuário.
CONVERSYS_SOFTDESK_IMPORT_PROFILE_USER_KEY_COLUMN = os.environ.get(
    "CONVERSYS_SOFTDESK_IMPORT_PROFILE_USER_KEY_COLUMN", ""
).strip()
# Painel validação Softdesk: máximo de linhas do SELECT em ``user_profiles``.
SOFTDESK_VALIDATION_USER_PROFILES_LIMIT = int(
    os.environ.get("SOFTDESK_VALIDATION_USER_PROFILES_LIMIT", "500")
)
# Painel validação: máximo de linhas exibidas da tabela ``softdesk_usuario_imports`` após gravar o JSON.
SOFTDESK_VALIDATION_IMPORT_PREVIEW_LIMIT = int(
    os.environ.get("SOFTDESK_VALIDATION_IMPORT_PREVIEW_LIMIT", "2000")
)
# Painel validação: após buscar JSON da API, resolve e-mail → id na tabela de usuários do Conversys.
CONVERSYS_SOFTDESK_API_USERS_TABLE = os.environ.get(
    "CONVERSYS_SOFTDESK_API_USERS_TABLE", "users"
).strip()
CONVERSYS_SOFTDESK_API_USERS_TABLE_SCHEMA = os.environ.get(
    "CONVERSYS_SOFTDESK_API_USERS_TABLE_SCHEMA", ""
).strip()
CONVERSYS_SOFTDESK_API_USERS_EMAIL_COLUMN = os.environ.get(
    "CONVERSYS_SOFTDESK_API_USERS_EMAIL_COLUMN", "email"
).strip()
# Colunas onde o e-mail de login pode estar (ex.: ``auth_user`` com e-mail em ``username`` ou ``email_address``).
# Só entram na query as que existirem na tabela.
CONVERSYS_SOFTDESK_API_USERS_MATCH_COLUMNS = os.environ.get(
    "CONVERSYS_SOFTDESK_API_USERS_MATCH_COLUMNS",
    "email,email_address,username",
).strip()
CONVERSYS_SOFTDESK_API_USERS_PK_COLUMN = os.environ.get(
    "CONVERSYS_SOFTDESK_API_USERS_PK_COLUMN", "id"
).strip()
# JSON: listas de chaves no JSON onde procurar a lista (opcional). Padrão cobre atividades, listaAtividades, etc.
DOSSIE_ATIVIDADE_LIST_KEYS = os.environ.get("DOSSIE_ATIVIDADE_LIST_KEYS", "").strip()
# JSON: aliases extras por coluna, ex.: {"descricao":["meuCampoTexto"]}
DOSSIE_ATIVIDADE_FIELD_MAP_JSON = os.environ.get("DOSSIE_ATIVIDADE_FIELD_MAP_JSON", "").strip()
# Legado: o status do dossiê passou a ser resolvido por CONVERSYS_STATUS_CHAMADO_CONFIG_TABLE (codigo_integracao).
DOSSIE_STATUS_MAP_JSON = os.environ.get("DOSSIE_STATUS_MAP_JSON", "").strip()
# JSON opcional: lista de chaves onde está o objeto do chamado antes do padrão interno, ex.: ["meuRetorno","dados.chamado"]
DOSSIE_CHAMADO_BRANCH_KEYS = os.environ.get("DOSSIE_CHAMADO_BRANCH_KEYS", "").strip()
# Se no futuro o filtro incremental existir no backend, defina true e o nome do query param em SOFTDESK_UPDATED_SINCE_QUERY_PARAM.
CONVERSYS_LIST_SEND_UPDATED_SINCE = os.environ.get("CONVERSYS_LIST_SEND_UPDATED_SINCE", "false").lower() in (
    "1",
    "true",
    "yes",
)

# Payload versioning / metrics hooks (documented defaults)
INTEGRATION_DEFAULT_PAYLOAD_VERSION = os.environ.get("INTEGRATION_PAYLOAD_VERSION", "1")
