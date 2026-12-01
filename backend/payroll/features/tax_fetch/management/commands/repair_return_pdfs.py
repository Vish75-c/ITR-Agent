"""Repair filed-return PDFs saved before the agent unwrapped the live portal's Java wrapper.

    python manage.py repair_return_pdfs            # show what would change
    python manage.py repair_return_pdfs --apply    # do it

1. Every stored PDF that starts with the Java-serialisation header (AC ED 00 05) is rewritten
   as the plain PDF inside it; its FetchedFile row gets the new size and SHA-256.
2. Extra copies of the same filing's PDF (<name>_v2.pdf, _v3, ... next to <name>.pdf) are
   deleted with their rows. They came from downloading a wrapped PDF again: the portal builds
   the PDF afresh on every download, so the copies never matched. JSON versions are kept.
Each change is written to the audit log.
"""

import re
from collections import defaultdict
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand

from ... import services, storage
from ...models import AuditEvent, FetchedFile

VERSION_RE = re.compile(r"^(?P<base>ITR(?:-V)?_.+?)_v(?P<n>\d+)\.pdf$")


class Command(BaseCommand):
    help = "Unwrap Java-wrapped filed-return PDFs and delete their duplicate _vN copies."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="make the changes (default: only show them)")

    def handle(self, *args, apply=False, **opts):
        media_dir = Path(settings.TAX_FETCH["MEDIA_DIR"]).resolve()
        pdfs = [p for p in media_dir.rglob("*.pdf")
                if not {"_rejected", "_screens"} & set(p.relative_to(media_dir).parts)]
        rows = {Path(f.absolute_path).resolve(): f for f in FetchedFile.objects.select_related("customer")}
        verb = "" if apply else "would "

        unwrapped = 0
        for p in sorted(pdfs):
            with open(p, "rb") as fh:
                if not fh.read(4).startswith(storage.JAVA_SERIAL_MAGIC):
                    continue
            unwrapped += 1
            self.stdout.write(f"  {verb}unwrap  {p.relative_to(media_dir)}")
            if not apply:
                continue
            if not storage.unwrap_java_pdf(p):
                self.stdout.write(self.style.WARNING(f"    no complete PDF inside; left as it is"))
                unwrapped -= 1
                continue
            row = rows.get(p.resolve())
            if row:
                old = row.sha256
                row.size, row.sha256 = p.stat().st_size, storage.sha256_of(p)
                row.save(update_fields=["size", "sha256"])
                services.audit(AuditEvent.Action.FILE_SAVED, customer=row.customer, file=row,
                               reason="repaired: unwrapped the portal's Java-wrapped PDF", old_sha256=old)

        deleted = defaultdict(list)
        for p in sorted(pdfs):
            m = VERSION_RE.match(p.name)
            if not m or not (p.parent / f"{m['base']}.pdf").exists():
                continue
            row = rows.get(p.resolve())
            self.stdout.write(f"  {verb}delete  {p.relative_to(media_dir)}  (copy of {m['base']}.pdf)")
            if not apply:
                continue
            p.unlink()
            if row:
                deleted[row.customer].append(row.path)
                row.delete()
        for customer, paths in deleted.items():
            services.audit(AuditEvent.Action.FILES_DELETED, customer=customer, count=len(paths), paths=paths,
                           reason="repair: duplicate copies of the same filing's PDF")

        n_deleted = sum(1 for p in pdfs if VERSION_RE.match(p.name) and (p.parent / f"{VERSION_RE.match(p.name)['base']}.pdf").exists())
        self.stdout.write(self.style.SUCCESS(
            f"{'Done' if apply else 'Dry run'}: {unwrapped} PDFs {'unwrapped' if apply else 'to unwrap'}, "
            f"{n_deleted} duplicate copies {'deleted' if apply else 'to delete'}."
            + ("" if apply else " Run with --apply to make the changes.")))
