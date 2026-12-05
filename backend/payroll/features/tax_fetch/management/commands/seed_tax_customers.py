"""Load the TaxDesk (mock) test taxpayers, and optionally a staff login for the app.

    python manage.py seed_tax_customers [--staff-user staff --staff-password ...]
"""

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand

from ... import services
from ...models import STAFF_WORKSPACE, TaxCustomer

TEST_TAXPAYERS = [
    ("ABCDE1234F", "Aarav Sharma"), ("BCDPM5678L", "Priya Menon"), ("CDEPK9012M", "Rohan Kapoor"),
    ("DEFPN3456N", "Ananya Nair"), ("EFGPR7890P", "Vikram Reddy"), ("FGHPJ2345Q", "Meera Joshi"),
]
TEST_PASSWORD = "Test@1234"  # the mock portal's password for every test taxpayer


class Command(BaseCommand):
    help = "Create the mock portal's test taxpayers (fictional) with consent recorded."

    def add_arguments(self, parser):
        parser.add_argument("--staff-user")
        parser.add_argument("--staff-password")

    def handle(self, *args, staff_user=None, staff_password=None, **opts):
        for pan, name in TEST_TAXPAYERS:
            if TaxCustomer.objects.filter(workspace=STAFF_WORKSPACE, pan=pan).exists():
                self.stdout.write(f"  exists  {pan} {name}")
                continue
            services.add_customer(pan=pan, name=name, password=TEST_PASSWORD,
                                  consent_note="Fictional test taxpayer on the TaxDesk (mock) portal")
            self.stdout.write(f"  added   {pan} {name}")
        if staff_user:
            User = get_user_model()
            user, created = User.objects.get_or_create(username=staff_user, defaults={"is_staff": True})
            if staff_password:
                user.set_password(staff_password)
                user.save()
            self.stdout.write(f"  staff user {staff_user} {'created' if created else 'updated'}")
