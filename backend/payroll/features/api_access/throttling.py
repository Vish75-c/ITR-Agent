"""Per-client rate limit: a fixed one-minute window counted atomically in the cache.

DRF's SimpleRateThrottle reads a list, appends and writes it back: two requests at once can
both read the old list and one increment is lost. Here each request does cache.add (create
the window's counter if missing) and cache.incr (atomic in Redis; under a lock in Django's
local-memory cache), so the count is exact under any concurrency. Production must use a
shared cache (Redis, see CACHES in settings) so every API process counts together.
"""

import time

from django.core.cache import cache
from rest_framework.throttling import BaseThrottle

from .principal import ApiPrincipal

WINDOW_SECONDS = 60


class ApiKeyRateThrottle(BaseThrottle):
    def __init__(self, clock=time.time):
        self.clock = clock
        self._wait = None

    def allow_request(self, request, view):
        principal = request.user
        if not isinstance(principal, ApiPrincipal):
            return True                          # unauthenticated requests are refused anyway
        limit = principal.client.rate_limit_per_minute
        if not limit:
            return True
        now = self.clock()
        window = int(now // WINDOW_SECONDS)
        count = increment(f"api-rate:{principal.client.pk}:{window}", ttl=WINDOW_SECONDS * 2)
        self._wait = WINDOW_SECONDS - (now % WINDOW_SECONDS)
        return count <= limit

    def wait(self):
        return self._wait


def increment(key, ttl):
    """Atomically add 1 to a cache counter, creating it at 0 first. Returns the new value."""
    for _ in range(3):
        cache.add(key, 0, timeout=ttl)           # no-op if it exists: never resets a count
        try:
            return cache.incr(key)
        except ValueError:                       # expired between add and incr: try again
            continue
    raise RuntimeError(f"Could not increment the rate counter {key}.")
