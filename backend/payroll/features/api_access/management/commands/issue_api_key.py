"""python manage.py issue_api_key --client quickloan [--name staging]

Issues another key for a client (e.g. for rotation: issue, switch over, then revoke the old
one). Prints the key ONCE."""

from django.core.management.base import BaseCommand, CommandError

from ... import registration
from ...models import ApiClient


class Command(BaseCommand):
    help = "Issue a new API key for a client (printed once)."

    def add_arguments(self, parser):
        parser.add_argument("--client", required=True, help="client slug")
        parser.add_argument("--name", default="")

    def handle(self, *args, client, name, **opts):
        c = ApiClient.objects.filter(slug=client).first()
        if c is None:
            raise CommandError(f"No client with slug {client!r}.")
        key, new = registration.issue_key(c, name)
        self.stdout.write(self.style.WARNING(f"New key for {c.slug} (prefix {key.prefix}). Shown once:"))
        self.stdout.write(f"  {new.raw}")
