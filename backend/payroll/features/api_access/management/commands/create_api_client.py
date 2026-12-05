"""python manage.py create_api_client --name "QuickLoan" [--slug quickloan] [--webhook-url URL]
                                      [--rate 120] [--quota 1000] [--key-name production]

Registers a client company and issues its first API key. Prints the API key and the webhook
signing secret ONCE: hand them to the client over a secure channel; neither can be shown again.
"""

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from ... import registration


class Command(BaseCommand):
    help = "Register a client company and print its first API key and webhook secret (shown once)."

    def add_arguments(self, parser):
        parser.add_argument("--name", required=True)
        parser.add_argument("--slug")
        parser.add_argument("--webhook-url", default="")
        parser.add_argument("--rate", type=int, help="requests per minute (0 = no limit)")
        parser.add_argument("--quota", type=int, help="jobs per day (0 = no limit)")
        parser.add_argument("--key-name", default="production")

    def handle(self, *args, name, slug, webhook_url, rate, quota, key_name, **opts):
        try:
            with transaction.atomic():
                reg = registration.register_client(name=name, slug=slug, webhook_url=webhook_url,
                                                   rate_limit_per_minute=rate, daily_quota=quota)
                _, new = registration.issue_key(reg.client, key_name)
        except registration.RegistrationError as e:
            raise CommandError(e.message) from e
        c = reg.client
        self.stdout.write(self.style.SUCCESS(f"Client {c.name} ({c.slug}) registered, workspace {c.workspace}."))
        self.stdout.write(f"  rate limit     {c.rate_limit_per_minute or 'none'} requests/min")
        self.stdout.write(f"  daily quota    {c.daily_quota or 'none'} jobs/day")
        self.stdout.write(f"  webhook URL    {c.webhook_url or '(not set: the client must poll)'}")
        self.stdout.write(self.style.WARNING("Shown once. Give these to the client securely:"))
        self.stdout.write(f"  API key        {new.raw}")
        self.stdout.write(f"  webhook secret {reg.webhook_secret}")
