"""
Base Django settings shared by all environments.
"""

import sys
from pathlib import Path

import environ
from celery.schedules import crontab
from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent.parent

env = environ.Env(
    DEBUG=(bool, False),
    ALLOWED_HOSTS=(list, ["10.10.96.138", "localhost", "127.0.0.1", "ember.bhm.li"]),
    CSRF_TRUSTED_ORIGINS=(
        list,
        ["https://ember.bhm.li", "http://10.10.96.138", "http://localhost"],
    ),
    INTERNAL_IPS=(list, ["127.0.0.1"]),
    # SECRET_KEY has no default — raises ImproperlyConfigured if not set
    DATABASE_URL=(str, f"sqlite:///{BASE_DIR / 'data' / 'db.sqlite3'}"),
    REDIS_URL=(str, "redis://localhost:6379/0"),
    MEDIA_MOUNT_POINT=(str, ""),
    # MCP server reverse proxy (see core/mcp_proxy.py)
    MCP_PROXY_ENABLED=(bool, True),
    MCP_UPSTREAM_URL=(str, "http://127.0.0.1:8766"),
    ZIPLINE_URL=(str, ""),
    ZIPLINE_TOKEN=(str, ""),
    ASK_EMBER_ORCA_BOT_ID=(str, ""),
    ASK_EMBER_ORCA_CLI=(str, ""),
    ASK_EMBER_ORCA_MAILBOX=(str, ""),
    # Optional path to standalone Rust ember-engine CLI binary (Path B feature flag).
    # When empty, brand asset SVG->PNG/PDF downloads use cairosvg as before.
    EMBER_ENGINE_BIN=(str, ""),
)

environ.Env.read_env(BASE_DIR / ".env")

SECRET_KEY = env("SECRET_KEY")
DEBUG = env("DEBUG")

# Bearer token for Django Ninja PrintOps API (/api/*). Fail closed if unset.
# PRINTOPS_API_TOKEN is preferred; FIREMAN_API_TOKEN is accepted as an alias.
PRINTOPS_API_TOKEN = (
    env("PRINTOPS_API_TOKEN", default="") or env("FIREMAN_API_TOKEN", default="")
).strip()
ALLOWED_HOSTS = env("ALLOWED_HOSTS")
CSRF_TRUSTED_ORIGINS = env("CSRF_TRUSTED_ORIGINS")
INTERNAL_IPS = env("INTERNAL_IPS")

# Publish the loopback-only MCP server under Ember's hostname (core/mcp_proxy.py).
# Disable to serve MCP straight from its own port instead.
MCP_PROXY_ENABLED = env("MCP_PROXY_ENABLED")
MCP_UPSTREAM_URL = env("MCP_UPSTREAM_URL")

# Shared Zipline instance used by the Links page. The token is a user API token.
ZIPLINE_URL = env("ZIPLINE_URL").strip().rstrip("/")
ZIPLINE_TOKEN = env("ZIPLINE_TOKEN").strip()
ASK_EMBER_ORCA_BOT_ID = env("ASK_EMBER_ORCA_BOT_ID").strip()
ASK_EMBER_ORCA_CLI = env("ASK_EMBER_ORCA_CLI").strip()
ASK_EMBER_ORCA_MAILBOX = env("ASK_EMBER_ORCA_MAILBOX").strip()
EMBER_ENGINE_BIN = env("EMBER_ENGINE_BIN").strip()
ASK_EMBER_ORCA_BOT_DIR = Path(
    env("ASK_EMBER_ORCA_BOT_DIR", default="").strip()
    or Path.home() / ".orca" / "bots" / "ember"
)

# Application definition
INSTALLED_APPS = [
    "django_daisy",  # must be before django.contrib.admin
    "daphne",
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.humanize",  # required by django-daisy
    # Third-party
    "channels",
    "ninja",
    # Kept in INSTALLED_APPS because templates/base.html loads its tag library;
    # its middleware and URLs are only mounted in dev.py when DEBUG=True.
    "django_browser_reload",
    # Local
    "core",
    # Apps
    "apps.jobs",
    "apps.impose",
    "apps.cutter",
    "apps.routing",
    "apps.mailmerge",
    "apps.brand_assets",
    "apps.tracking",
    "apps.estimates",
]

AUTH_USER_MODEL = "core.User"

AUTHENTICATION_BACKENDS = [
    "core.backends.EmailOrUsernameBackend",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "core.context_processors.AskEmberJobMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    # Wagtail middleware removed
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "core.context_processors.disk_usage",
                "core.context_processors.toner_levels",
                "core.context_processors.ask_ember",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

# Database
DATABASES = {
    "default": env.db("DATABASE_URL"),
}

# Password validation
AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"
    },
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# Internationalization
LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

# Static files
STATIC_URL = "/static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"
STORAGES = {
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedStaticFilesStorage",
    },
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
}

# Media files
MEDIA_URL = "/media/"
# Assets directory root (can be overridden via env in deployment)
ASSETS_DIR = BASE_DIR / "assets"
# Runtime printer assets such as USPS fonts.
# Defaults to assets/printer inside the repo, and can point to a read-only
# bind mount in Docker for large/gitignored runtime files.
PRINTER_ASSETS_DIR = Path(
    env("PRINTER_ASSETS_DIR", default=str(ASSETS_DIR / "printer"))
)
# Store uploaded media under assets/media for easier packaging/deploy
MEDIA_ROOT = Path(env("MEDIA_ROOT", default=str(ASSETS_DIR / "media")))
# Mount point for the dedicated media disk (e.g. /mnt/media).
# When set, disk usage stats report the whole disk rather than just MEDIA_ROOT.
# Set MEDIA_MOUNT_POINT=/mnt/media in .env once the disk is mounted.
_media_mount = env("MEDIA_MOUNT_POINT", default="")
MEDIA_MOUNT_POINT = Path(_media_mount) if _media_mount else MEDIA_ROOT

# Fiery print queue username shown on the Fiery job list
FIERY_PRINT_USER = env("FIERY_PRINT_USER", default="Ember")

# Fiery routing transport feature flag:
#   "api" (default)  — Fiery REST API v5 Hold-only path
#   "cups"           — legacy CUPS lpr/lp fallback path
FIERY_TRANSPORT = env("FIERY_TRANSPORT", default="api").strip().lower() or "api"
if FIERY_TRANSPORT not in {"cups", "api"}:
    raise ImproperlyConfigured(
        f"Invalid FIERY_TRANSPORT={FIERY_TRANSPORT!r}; expected 'cups' or 'api'."
    )

# Fiery REST API connection & credentials (shared by apps.routing and apps.tracking).
# FIERY_IP is preferred; FIERY_HOST is accepted as an alias.
FIERY_IP = (
    env("FIERY_IP", default="").strip()
    or env("FIERY_HOST", default="").strip()
    or "10.10.96.103"
)
FIERY_HOST = FIERY_IP
FIERY_API_USER = env("FIERY_API_USER", default="admin")
FIERY_API_PASS = env("FIERY_API_PASS", default="")
# Access key registered in Fiery Configure → Security → API Access Rights
FIERY_API_KEY = env("FIERY_API_KEY", default="")
FIERY_VERIFY_SSL = env.bool("FIERY_VERIFY_SSL", default=False)
# IPP endpoint used to ask the Fiery which jobs it has printed (Get-Jobs)
FIERY_IPP_URI = env("FIERY_IPP_URI", default="ipp://10.10.96.103/ipp/print")

# ── Preflight constants ──────────────────────────────────────────────────────
# Required bleed (0.125" = 9pt)
BLEED_PT = env.float("BLEED_PT", default=9.0)
# Expected Canva crop-mark zone per side
CANVA_MARGIN_PT = env.float("CANVA_MARGIN_PT", default=17.0)
# Tolerance around Canva detection (±5pt)
CANVA_WIGGLE_PT = env.float("CANVA_WIGGLE_PT", default=5.0)
# Rounding tolerance for exact size match
SIZE_TOLERANCE_PT = env.float("SIZE_TOLERANCE_PT", default=1.0)
# Aspect-ratio mismatch threshold (%)
AR_TOLERANCE_PCT = env.float("AR_TOLERANCE_PCT", default=2.0)
# Below this DPI: will pixelate (critical)
DPI_MINIMUM = env.int("DPI_MINIMUM", default=150)
# Below this DPI: marginal quality warning
DPI_WARN = env.int("DPI_WARN", default=300)
# Minimum distance from trim edge to live content (pt)
SAFE_ZONE_PT = env.float("SAFE_ZONE_PT", default=9.0)
# RGB colorspace triggers warning when False
ALLOW_RGB = env.bool("ALLOW_RGB", default=False)
# Spot/Pantone colors allowed without warning
ALLOW_SPOT = env.bool("ALLOW_SPOT", default=True)

# ── File upload limits ───────────────────────────────────────────────────────
# Maximum PDF upload size in bytes (default: 50 MB)
MAX_PDF_UPLOAD_BYTES = env.int("MAX_PDF_UPLOAD_BYTES", default=50 * 1024 * 1024)

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Authentication
LOGIN_URL = "/accounts/login/"
LOGIN_REDIRECT_URL = "/jobs/"
LOGOUT_REDIRECT_URL = "/accounts/login/"

# Email
EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"
EMAIL_HOST = env("EMAIL_HOST", default="localhost")
EMAIL_PORT = env.int("EMAIL_PORT", default=587)
EMAIL_USE_TLS = env.bool("EMAIL_USE_TLS", default=True)
EMAIL_HOST_USER = env("EMAIL_HOST_USER", default="")
EMAIL_HOST_PASSWORD = env("EMAIL_HOST_PASSWORD", default="")
DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", default="noreply@example.com")

# Logging
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "verbose": {
            "format": "{levelname} {asctime} {module} {process:d} {thread:d} {message}",
            "style": "{",
        },
        "simple": {
            "format": "{levelname} {message}",
            "style": "{",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "simple",
        },
    },
    "root": {
        "handlers": ["console"],
        "level": "WARNING",
    },
    "loggers": {
        "django": {
            "handlers": ["console"],
            "level": env("DJANGO_LOG_LEVEL", default="INFO"),
            "propagate": False,
        },
        "celery": {
            "level": "INFO",
            "propagate": True,
        },
    },
}

# Django Channels
CHANNEL_LAYERS = {
    "default": {
        "BACKEND": "channels.layers.InMemoryChannelLayer",
    }
}

# Cache & Celery
REDIS_URL = env("REDIS_URL").strip()
_RUNNING_TESTS = "pytest" in sys.modules or "test" in sys.argv
if env("REDIS_URL", default="").strip() and not DEBUG and not _RUNNING_TESTS:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.redis.RedisCache",
            "LOCATION": REDIS_URL,
            "KEY_PREFIX": "ember",
        }
    }
else:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "LOCATION": "ember-local",
        }
    }

CELERY_BROKER_URL = REDIS_URL
CELERY_RESULT_BACKEND = REDIS_URL
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TASK_SERIALIZER = "json"
CELERY_RESULT_SERIALIZER = "json"
CELERY_TIMEZONE = TIME_ZONE
# Tune worker for heavy PDF tasks on modest hosts (avoid backlog + bound RSS).
# All task callers are fire-and-forget DB updaters (no AsyncResult/.get() reads).
CELERY_WORKER_PREFETCH_MULTIPLIER = env.int(
    "CELERY_WORKER_PREFETCH_MULTIPLIER", default=1
)
CELERY_WORKER_CONCURRENCY = env.int("CELERY_WORKER_CONCURRENCY", default=2)
CELERY_WORKER_MAX_TASKS_PER_CHILD = env.int(
    "CELERY_WORKER_MAX_TASKS_PER_CHILD", default=30
)
# Note: Celery expects kilobytes here (512_000 KB ≈ 500 MB).
CELERY_WORKER_MAX_MEMORY_PER_CHILD = env.int(
    "CELERY_WORKER_MAX_MEMORY_PER_CHILD", default=512_000
)
CELERY_TASK_IGNORE_RESULT = env.bool("CELERY_TASK_IGNORE_RESULT", default=True)
CELERY_BEAT_SCHEDULE = {
    "purge-old-print-jobs": {
        "task": "apps.jobs.tasks.purge_old_jobs_task",
        "schedule": crontab(hour=3, minute=15),
    },
    # Ask the printer whether recently sent jobs have actually printed.
    "reconcile-printer-status": {
        "task": "apps.routing.tasks.reconcile_printer_status_task",
        "schedule": 120.0,
    },
    # Import completed Fiery jobs into PrintLog for accounting.
    "sync-fiery-job-log": {
        "task": "apps.tracking.tasks.sync_fiery_logs_task",
        "schedule": 900.0,
    },
    "cleanup-qr-logos": {
        "task": "core.tasks.cleanup_qr_logos_task",
        "schedule": crontab(hour=3, minute=30),
    },
}

# django-daisy admin theme. The site class replaces DaisyAdminSite in ready().
DEFAULT_ADMIN_SITE_CLASS = "core.admin_site.EmberAdminSite"
DAISY_SETTINGS = {
    "SITE_TITLE": "Ember",
    "SITE_HEADER": "Ember",
    "INDEX_TITLE": "Admin",
    "DEFAULT_THEME": "ember",
    "DONT_SUPPORT_ME": True,
    "SHOW_THEME_SELECTOR": True,
    "EXTRA_STYLES": ["/static/css/themes.css", "/static/css/admin.css"],
    "THEME_LIST": [
        {"name": "Ember", "value": "ember"},
        {"name": "Ember Dark", "value": "ember-dark"},
    ],
    # Replaces the package default, including the military icon on auth.
    "APPS_REORDER": {
        "admin": {"hide": True},
        "auth": {"name": "Groups", "priority": 15, "icon": ""},
    },
}
