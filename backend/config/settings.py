"""Django settings for the ITR Agent backend (tax-fetch feature)."""

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

SECRET_KEY = os.environ["DJANGO_SECRET_KEY"]
DEBUG = os.environ.get("DJANGO_DEBUG", "0") == "1"
ALLOWED_HOSTS = ["localhost", "127.0.0.1"] + [
    h.strip() for h in os.environ.get("DJANGO_EXTRA_ALLOWED_HOSTS", "").split(",") if h.strip()]
# The React app (Vite, port 5173) proxies /api to Django, so requests are same-origin.
CSRF_TRUSTED_ORIGINS = ["http://localhost:5173", "http://127.0.0.1:5173"]
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "payroll.features.tax_fetch.apps.TaxFetchConfig",
    "payroll.features.api_access.apps.ApiAccessConfig",
    "payroll.features.fetch_jobs.apps.FetchJobsConfig",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"
TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "DIRS": [],
    "APP_DIRS": True,
    "OPTIONS": {"context_processors": [
        "django.template.context_processors.request",
        "django.contrib.auth.context_processors.auth",
        "django.contrib.messages.context_processors.messages",
    ]},
}]
WSGI_APPLICATION = "config.wsgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.environ.get("PGDATABASE", "itr_agent"),
        "USER": os.environ.get("PGUSER", ""),
        "PASSWORD": os.environ.get("PGPASSWORD", ""),
        "HOST": os.environ.get("PGHOST", ""),
        "PORT": os.environ.get("PGPORT", ""),
    }
}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
]
LANGUAGE_CODE = "en-in"
TIME_ZONE = "Asia/Kolkata"
USE_I18N = True
USE_TZ = True
STATIC_URL = "static/"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Fetched tax files live here. Deliberately NOT served by any URL: signed-in users
# open them through the protected, audited download endpoint.
MEDIA_ROOT = BASE_DIR / "media"

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": ["rest_framework.authentication.SessionAuthentication"]
    + (["rest_framework.authentication.BasicAuthentication"] if DEBUG else []),
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
}

# Shared cache: the public API's rate-limit counters. Local memory is per process (fine for one
# dev server); production with several API processes must set CACHE_URL=redis://... so they
# all count together (pip install redis).
CACHES = {"default": {"BACKEND": "django.core.cache.backends.redis.RedisCache",
                      "LOCATION": os.environ["CACHE_URL"]}} if os.environ.get("CACHE_URL") else {
    "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}

# ---- public API for client companies (api_access feature)
PUBLIC_API = {
    # Webhook URLs must be https; plain http only for local development.
    "ALLOW_HTTP_WEBHOOKS": os.environ.get("PUBLIC_API_ALLOW_HTTP_WEBHOOKS", "1" if DEBUG else "0") == "1",
    # The portal every client job logs in to (clients never choose it).
    "PORTAL_URL": os.environ.get("PUBLIC_API_PORTAL_URL", "https://www.incometax.gov.in/iec/foportal"),
    # Prefix for links in responses and webhooks, e.g. https://api.example.com ("" = relative).
    "BASE_URL": os.environ.get("PUBLIC_API_BASE_URL", ""),
    # Job files are deleted this long after the job finishes (decided: 3 hours).
    "FILE_RETENTION_SECONDS": int(os.environ.get("PUBLIC_API_FILE_RETENTION_SECONDS", str(3 * 3600))),
    "PURGE_INTERVAL_SECONDS": int(os.environ.get("PUBLIC_API_PURGE_INTERVAL_SECONDS", "60")),
}

# ---- tax-fetch feature
TAX_FETCH = {
    "FERNET_KEY": os.environ.get("TAX_FETCH_FERNET_KEY", ""),
    "MEDIA_DIR": MEDIA_ROOT / "tax_fetch",
    "PORTAL_URL": os.environ.get("TAX_PORTAL_URL", "http://localhost:8300"),
    # mock (bundled TaxDesk) | real (e.g. incometax.gov.in) | auto (detect on first page).
    "PORTAL_KIND": os.environ.get("TAX_FETCH_PORTAL_KIND", "auto"),
    "CAPTCHA_MODE": os.environ.get("TAX_FETCH_CAPTCHA_MODE", "test"),  # test (live portal: ddddocr) | ddddocr | auto (Claude Code) | human
    "OTP_MODE": os.environ.get("TAX_FETCH_OTP_MODE", "test"),          # test | human
    "LLM": os.environ.get("TAX_FETCH_LLM", "auto"),                    # auto | groq | api | cli | relay | none
    "NAVIGATION": os.environ.get("TAX_FETCH_NAVIGATION", "fixed"),     # fixed (deterministic) | llm
    # Off for mock portals with fictional accounts. A real deployment MUST set this to 1
    # (DPDP Act, 2023): then every customer needs a recorded consent before any run.
    "REQUIRE_CONSENT": os.environ.get("TAX_FETCH_REQUIRE_CONSENT", "0") == "1",
    # How long a run waits for a person to answer a "Needs you" request (seconds). The CAPTCHA
    # one gives time to open the inbox and type the characters; override per deployment.
    "HUMAN_TIMEOUT_SECONDS": {
        "captcha": int(os.environ.get("TAX_FETCH_CAPTCHA_TIMEOUT", "300")),
        "otp": int(os.environ.get("TAX_FETCH_OTP_TIMEOUT", "300")),
    },
    "WORKER_POLL_SECONDS": 2,
}

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "loggers": {"tax_fetch": {"handlers": ["console"], "level": "INFO"},
                "api_access": {"handlers": ["console"], "level": "INFO"},
                "fetch_jobs": {"handlers": ["console"], "level": "INFO"}},
}
