"""
Settings for the local TaxDocs app.

This app is meant to run ONLY on the user's own Mac, bound to 127.0.0.1.
All data (database, encryption key) lives in ./data next to this project.
Downloaded documents go to ~/Downloads/TaxDocs/<Assessee name>/.
"""
import os
import secrets
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get('TAXDOCS_DATA_DIR', BASE_DIR / 'data'))
DATA_DIR.mkdir(parents=True, exist_ok=True)

DOWNLOADS_ROOT = Path(os.environ.get('TAXDOCS_DOWNLOADS', Path.home() / 'Downloads' / 'TaxDocs'))


def _read_or_create_secret(path: Path, factory) -> str:
    if path.exists():
        return path.read_text().strip()
    value = factory()
    path.write_text(value)
    os.chmod(path, 0o600)
    return value


SECRET_KEY = _read_or_create_secret(DATA_DIR / 'secret.key', lambda: secrets.token_urlsafe(50))

DEBUG = os.environ.get('TAXDOCS_DEBUG') == '1'

# Local-only app: never listen for or accept other hosts.
ALLOWED_HOSTS = ['127.0.0.1', 'localhost']

INSTALLED_APPS = [
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'downloader',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'taxdocs.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'taxdocs.wsgi.application'

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': DATA_DIR / 'db.sqlite3',
        # The background worker writes the job log while pages read it.
        'OPTIONS': {'timeout': 20},
    }
}

SESSION_ENGINE = 'django.contrib.sessions.backends.signed_cookies'
MESSAGE_STORAGE = 'django.contrib.messages.storage.cookie.CookieStorage'

LANGUAGE_CODE = 'en-in'
TIME_ZONE = 'Asia/Kolkata'
USE_I18N = False
USE_TZ = True

STATIC_URL = 'static/'
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'
