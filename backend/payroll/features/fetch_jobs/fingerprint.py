"""A keyed fingerprint of (PAN, password), so a password the portal already rejected is not
sent again. Repeated wrong passwords lock the taxpayer's portal account.

HMAC-SHA256 with a key derived from SECRET_KEY: without that key it cannot be tested
against guesses. It is stored only while a job runs and after a wrong_password /
account_locked result, and cleared on any other outcome.
"""

import hashlib
import hmac

from django.conf import settings

REJECTED_CODES = ("wrong_password", "account_locked")


def _key():
    return hashlib.sha256(b"fetch_jobs.password_fingerprint:" + settings.SECRET_KEY.encode()).digest()


def password_fingerprint(pan, password):
    return hmac.new(_key(), f"{pan}\x00{password}".encode(), hashlib.sha256).hexdigest()
