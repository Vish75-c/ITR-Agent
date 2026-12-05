"""API key format, generation and hashing. Pure functions: no database, no Django.

A key looks like  itr_live_<prefix>_<secret>
    prefix  8 hex characters, stored in clear: identifies the key in the admin and logs
    secret  43 URL-safe characters (256 random bits), never stored

Only the SHA-256 of the whole key is stored. A slow hash (bcrypt) is not needed: the key is
random with 256 bits of entropy, so it cannot be guessed from its hash; and SHA-256 lets the
key be looked up by an indexed equality match in constant time per request.
"""

import hashlib
import re
import secrets
from dataclasses import dataclass

KEY_SCHEME = "itr_live"
KEY_RE = re.compile(rf"^{KEY_SCHEME}_(?P<prefix>[0-9a-f]{{8}})_(?P<secret>[A-Za-z0-9_-]{{43}})$")


@dataclass(frozen=True)
class NewKey:
    raw: str         # shown to the client once, then forgotten
    prefix: str
    key_hash: str

    def __repr__(self):  # never print the secret
        return f"NewKey(prefix={self.prefix!r}, raw='***')"

    __str__ = __repr__


def hash_key(raw):
    return hashlib.sha256(raw.encode()).hexdigest()


def generate_key():
    prefix, secret = secrets.token_hex(4), secrets.token_urlsafe(32)
    raw = f"{KEY_SCHEME}_{prefix}_{secret}"
    return NewKey(raw=raw, prefix=prefix, key_hash=hash_key(raw))


def looks_like_key(raw):
    """Cheap shape check before touching the database."""
    return bool(raw) and KEY_RE.match(raw) is not None


def generate_webhook_secret():
    return f"whsec_{secrets.token_urlsafe(32)}"
