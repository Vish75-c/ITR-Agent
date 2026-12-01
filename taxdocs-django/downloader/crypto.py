"""Encrypt portal passwords at rest with a key stored only on this Mac."""
import os

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings

_KEY_FILE = settings.DATA_DIR / 'fernet.key'
_fernet = None


def _get() -> Fernet:
    global _fernet
    if _fernet is None:
        if not _KEY_FILE.exists():
            _KEY_FILE.write_bytes(Fernet.generate_key())
            os.chmod(_KEY_FILE, 0o600)
        _fernet = Fernet(_KEY_FILE.read_bytes().strip())
    return _fernet


def encrypt(plain: str) -> str:
    return _get().encrypt(plain.encode()).decode()


def decrypt(token: str) -> str:
    if not token:
        return ''
    try:
        return _get().decrypt(token.encode()).decode()
    except InvalidToken:
        raise ValueError('Stored password cannot be decrypted (was data/fernet.key replaced?)')
