"""Encrypt stored portal passwords. The key comes from TAX_FETCH_FERNET_KEY."""

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured


def _fernet():
    key = settings.TAX_FETCH.get("FERNET_KEY")
    if not key:
        raise ImproperlyConfigured("Set TAX_FETCH_FERNET_KEY to store portal passwords.")
    return Fernet(key.encode() if isinstance(key, str) else key)


def encrypt(text):
    return _fernet().encrypt(text.encode()).decode()


def decrypt(token):
    try:
        return _fernet().decrypt(token.encode()).decode()
    except InvalidToken as e:
        raise ImproperlyConfigured("Stored password cannot be decrypted with the current key.") from e
