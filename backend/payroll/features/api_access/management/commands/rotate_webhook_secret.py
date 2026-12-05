"""python manage.py rotate_webhook_secret --client quickloan

Replaces a client's webhook signing secret and prints the new one ONCE. Webhooks sent after
this are signed with the new secret."""

from django.core.management.base import BaseCommand, CommandError

from ... import registration
from ...models import ApiClient


class Command(BaseCommand):
    help = "Rotate a client's webhook signing secret (printed once)."

    def add_arguments(self, parser):
        parser.add_argument("--client", required=True, help="client slug")

    def handle(self, *args, client, **opts):
        c = ApiClient.objects.filter(slug=client).first()
        if c is None:
            raise CommandError(f"No client with slug {client!r}.")
        secret = registration.rotate_webhook_secret(c)
        self.stdout.write(self.style.WARNING(f"New webhook secret for {c.slug}. Shown once:"))
        self.stdout.write(f"  {secret}")
