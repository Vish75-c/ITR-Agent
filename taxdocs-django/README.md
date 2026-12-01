# TaxDocs: AIS downloader for Mac (Django), all financial years

Downloads the **AIS (Annual Information Statement) for every financial year**
from the Income Tax portal, using only the assessee's **PAN and portal password**.
It runs only on your Mac, at http://127.0.0.1:8765/.

## Start

Double-click **`start.command`** in Finder. The first run sets everything up,
then your browser opens on the app. Close the Terminal window to stop it.

## Use

1. **+ Add assessee** and enter the name, PAN and portal password. Leave the date of birth blank.
2. Click **Download** and choose a format:
   - **JSON**: the portal's AIS JSON. It is encrypted and opens in the AIS Utility, not as plain JSON.
   - **PDF**: readable, and unlocked automatically.
3. A Chrome window logs in and opens AIS. The app finds the financial-year selector and
   downloads AIS for each year, newest first, as `PAN_AIS_FY2025-26_<time>.pdf/.json`
   in `~/Downloads/TaxDocs/<Assessee name>/`. Each year can take a minute or two.

The date of birth (needed to unlock PDFs) is read from the portal automatically and
saved to the assessee. If one year fails, the others still download and the job
shows which years are missing. If the year selector can't be found, the app downloads
the year the page shows and lists the page's year-like controls in the log so the
selector can be fixed.

## How it works (phases)

| Phase | What happens | Code |
|---|---|---|
| 1. Login | PAN, secure-access page, password and consent, then the dashboard (handles dual login and the "Request is not authenticated" retry; waits for an OTP you type) | `portal.login` |
| 2. DOB | Read from the portal's own data; if not found there, from My Profile | `portal.DobCollector`, `dob.py` |
| 3. AIS portal | Menu, AIS (new tab), then past the instructions pages | `portal.open_ais_portal` |
| 4. Every year | Find the year selector (dropdown, custom dropdown or year buttons). For each year: select it, check the page shows it, then "Download AIS/TIS" and the AIS JSON/PDF row | `portal.download_ais_all_years` |
| 5. Post-process | Unlock PDFs, check JSON, optional single ZIP | `jobs._postprocess`, `unlock.py` |

## Data and privacy

- `data/db.sqlite3` holds the assessees and the job history. Portal passwords are encrypted with
  `data/fernet.key`, which never leaves this Mac. Back up both files together.
- The server only listens on 127.0.0.1, so other computers can't reach it.

## Tests

```bash
.venv/bin/python manage.py test downloader
```

These cover DOB parsing, unlocking, the job pipeline and the pages. The live portal
steps can only be checked with real credentials. If the portal changes, the job log
lists the page's buttons and fields at the failing step, so the selector in `portal.py` can be updated.
