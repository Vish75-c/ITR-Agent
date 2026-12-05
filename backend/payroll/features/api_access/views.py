from rest_framework.response import Response

from .http import ApiView


class MeView(ApiView):
    """GET /api/v1/me: which account this key belongs to, and its limits. Lets a client test
    its key without starting a job."""

    def get(self, request):
        c = self.principal.client
        return Response({"client": {"name": c.name, "slug": c.slug},
                         "limits": {"requests_per_minute": c.rate_limit_per_minute or None,
                                    "jobs_per_day": c.daily_quota or None},
                         "webhook_configured": bool(c.webhook_url)})
