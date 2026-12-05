"""Daily job quota per client company (days run midnight to midnight, Asia/Kolkata).

The policy does not know where jobs are stored: the feature that creates jobs passes a
UsageCounter. Race-free only when called with the client row locked
(ApiClient.objects.lock), inside the same transaction that creates the job, so two parallel
submissions cannot both see 'one left'.
"""

from datetime import datetime, time, timedelta
from typing import Protocol

from django.utils import timezone
from rest_framework import status

from .errors import ApiError


class UsageCounter(Protocol):
    def jobs_since(self, client, since: datetime) -> int: ...


class DailyQuotaPolicy:
    def __init__(self, counter: UsageCounter, clock=timezone.now):
        self.counter = counter
        self.clock = clock

    def ensure_within(self, client):
        """Raise 429 daily_quota_exceeded if the client has no job left today."""
        if not client.daily_quota:
            return
        now = timezone.localtime(self.clock())
        start = timezone.make_aware(datetime.combine(now.date(), time.min), now.tzinfo)
        if self.counter.jobs_since(client, start) >= client.daily_quota:
            retry = (start + timedelta(days=1) - now).total_seconds()
            raise ApiError("daily_quota_exceeded",
                           f"Daily limit of {client.daily_quota} jobs reached. It resets at midnight IST.",
                           status.HTTP_429_TOO_MANY_REQUESTS, retry_after=max(1, int(retry)))
