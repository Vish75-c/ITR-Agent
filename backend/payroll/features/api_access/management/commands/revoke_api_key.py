"""python manage.py revoke_api_key --prefix 3f9a1c2e

Revokes a key (the 8 characters after itr_live_). Refused from the next request on."""

from django.core.management.base import BaseCommand, CommandError

from ... import registration


class Command(BaseCommand):
    help = "Revoke an API key by its prefix."

    def add_arguments(self, parser):
        parser.add_argument("--prefix", required=True)

    def handle(self, *args, prefix, **opts):
        try:
            key = registration.revoke_key(prefix)
        except registration.RegistrationError as e:
            raise CommandError(e.message) from e
        self.stdout.write(self.style.SUCCESS(f"Key {key.prefix} of {key.client.slug} revoked at {key.revoked_at:%Y-%m-%d %H:%M}."))
