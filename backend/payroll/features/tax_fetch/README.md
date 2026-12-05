# Tax-fetch agent

Logs in to the TaxDesk (mock) portal and finds its way to the AIS page and View Filed Returns.
**Claude chooses every move on those two paths** (the default, `TAX_FETCH_NAVIGATION=llm`);
Playwright does the login, the downloads, the CAPTCHA and the checks, which must be exact.

### How navigation works (`navigation="llm"`)

After login, on each screen the agent:

1. checks with code whether it has arrived (the page id is `ais` / `filed-returns` and nothing blocks it);
2. otherwise lists the clickable elements on screen (menus marked "opens a menu" / "already open"),
   redacts the page text, and sends both to Claude with the goal and Claude's earlier moves;
3. checks the answer (a real element on screen, not logout/pay/submit/…), then **hovers** it if it
   opens a menu or **clicks** it otherwise, and goes back to 1.

At most 10 LLM moves per run. With `TAX_FETCH_NAVIGATION=fixed` (or no LLM available) the agent uses
the known menu clicks instead and asks Claude only on unknown screens.

Typical routes Claude chooses: dashboard → **AIS** link; dashboard → **View filed returns →** card
link; from a page without that link: **e-File ▾** → **Income Tax Returns ▸** → **View Filed Returns**.

- **Phase 4:** fresh browser → login (PAN, secure message, password, OTP) → AIS page.
- **Phase 5:** pick the financial year → Download → JSON → CAPTCHA → catch the download →
  check it → save it to `media/tax_fetch/<PAN>/FY<year>/AIS_<timestamp>.json` with its size and SHA-256.
- **Phase 5b:** e-File → Income Tax Returns → View Filed Returns → read every card → for the newest
  N years, download Form, Receipt and JSON → check each against its card → save under
  `media/tax_fetch/<PAN>/AY<year>/`, skipping files that have not changed.

## Run

```bash
cd mock_tax_portal && ./start.sh          # the portal must be running
cd backend
export ANTHROPIC_API_KEY=...              # optional: enables the LLM fallback
TAX_FETCH_PASSWORD='Test@1234' .venv/bin/python -m payroll.features.tax_fetch.cli fetch-ais --pan BCDPM5678L --fy 2024-25
TAX_FETCH_PASSWORD='Test@1234' .venv/bin/python -m payroll.features.tax_fetch.cli fetch-returns --pan EFGPR7890P --years 3
TAX_FETCH_PASSWORD='Test@1234' .venv/bin/python -m payroll.features.tax_fetch.cli reach-ais --pan BCDPM5678L
```

Flags: `--navigation llm|fixed`, `--headed` shows the browser, `--no-llm` never calls Claude, `--human-otp` asks you for the OTP,
`--human-captcha` saves the CAPTCHA image, opens it and asks you to type it, `--auto-captcha` reads it with the Claude Code CLI, `--fy` picks the year
(default: the latest).

### CAPTCHA and the downloaded file

| Step | What the agent does |
|---|---|
| CAPTCHA, test mode (`TAX_FETCH_CAPTCHA_MODE=test`) | types `TEST01` once; if the portal rejects it, stop with `captcha_rejected` (the portal is probably not in test mode) |
| CAPTCHA, ddddocr mode (`TAX_FETCH_CAPTCHA_MODE=ddddocr`; on a live portal also `test`) | keeps only the black text (the AIS lines are coloured) and reads it with ddddocr on this machine ([captcha_dddd.py](captcha_dddd.py), free, no API key, no network); up to `TAX_FETCH_CAPTCHA_MACHINE_TRIES` (3) tries, each with a fresh image, then stop with `captcha_rejected`: that AIS year is not fetched and the run carries on. Never goes to a person |
| CAPTCHA, auto mode (`TAX_FETCH_CAPTCHA_MODE=auto`) | screenshots the image and the Claude Code CLI reads it; up to `TAX_FETCH_CAPTCHA_MACHINE_TRIES` (3) tries, each with a fresh image, then stop with `captcha_rejected`. Never goes to a person |
| CAPTCHA, human mode | screenshots the image and asks a person; up to 3 tries, each with a fresh image |
| Portal in `CAPTCHA_MODE=off` | no popup appears; the agent takes the download straight away |
| Download | listens for Playwright's download event, then saves to a temp folder |
| Check | valid JSON, `pan` and `financial_year` match the request, all sections present; otherwise stop with `file_check_failed` and keep the file in `media/tax_fetch/_rejected/` |
| Save | moves it into `media/tax_fetch/<PAN>/FY<year>/` (folders `0700`, files `0600`) and returns a `SavedFile` with path, size, SHA-256 and time taken |

### Reading the CAPTCHA with ddddocr

[ddddocr](https://github.com/sml2h3/ddddocr) is a free OCR model that runs locally. It needs
onnxruntime, which does not install on Python 3.15, so it runs in a helper process
([captcha_dddd_helper.py](captcha_dddd_helper.py)) under its own Python 3.12 venv,
`backend/.venv-captcha` (`./start.sh` creates it from `requirements-captcha.txt`; the Docker
image installs it directly). Only the CAPTCHA picture goes to the helper.

The helper keeps only near-black pixels (`TAX_FETCH_DDDDOCR_BLACK_CUTOFF`, 120), which removes
the AIS CAPTCHA's coloured lines, then ddddocr reads it. On the two live AIS CAPTCHAs it was
tested on it read both right (the old Tesseract reader read neither; it was removed, and
`TAX_FETCH_CAPTCHA_MODE=ocr` now means ddddocr on a live portal). The first read takes ~4 s
while the model loads, later ones ~0.1 s. If the helper is missing, the download is given up (`captcha_rejected`).
CAPTCHAs never go to the "Needs you" inbox in this mode; only `TAX_FETCH_CAPTCHA_MODE=human` asks a person.

| Setting | Default |
|---|---|
| `TAX_FETCH_CAPTCHA_MACHINE_TRIES` | 3 answers per CAPTCHA, then that download is given up |
| `TAX_FETCH_DDDDOCR_PYTHON` | the Python with ddddocr (default: this one if it has it, else `backend/.venv-captcha`) |
| `TAX_FETCH_DDDDOCR_BLACK_CUTOFF` | 120: pixels darker than this count as text |

### How many years, which files

| Setting | Default | Meaning |
|---|---|---|
| `TAX_FETCH_AIS_YEARS` | `3` | AIS: the newest 3 financial years the portal lists (the running year included); `0` = all |
| `TAX_FETCH_AIS_DOCS` | `pdf` | AIS files per year: `pdf`, `json` or `json,pdf`. The PDF asks for no CAPTCHA on the live portal |
| `TAX_FETCH_RETURN_YEARS` | `3` | Filed returns: the newest 3 assessment years, every return filed for them; `0` = all |
| `TAX_FETCH_RETURN_DOCS` | `receipt,json` | Filed-return files downloaded per return; add `form` for the portal's own ITR PDF (~75-90 s and ~25 MB each) |
| `TAX_FETCH_RETURN_FORM_FROM_JSON` | `1` | Build the ITR PDF from the downloaded JSON instead (~1 s; see below) |

Picking one AIS year in the staff app fetches only that year. With the PDF only, the AIS view lists
each year's PDF but has no salary/TDS tables (those come from the JSON).

### Filed returns

`fetch_filed_returns(years=3)` returns a `FiledReturnsResult`: the cards it read (assessment year,
ITR form, filing type, filing date, acknowledgement number, status), the `SavedFile`s, and the years fetched.

| Button | Saved as | Check |
|---|---|---|
| Download Form | `AY<year>/ITR_<form>_<ack-no>.pdf` | PDF opens; PAN and ack number appear in its text |
| Download Receipt | `AY<year>/ITR-V_<ack-no>.pdf` | same |
| Download JSON | `AY<year>/ITR_<form>_<ack-no>.json` | valid JSON; `pan`, `ack_no`, `assessment_year` match the card |

A CAPTCHA is solved whenever the portal shows one (by default only for Download JSON).

**The ITR PDF is built from the JSON.** The portal's "Download Form" takes ~75-90 s per filing
(a ~25 MB PDF), so by default only the Receipt (ITR-V) and JSON are downloaded (~1 s each) and
[itr_pdf.py](itr_pdf.py) lays the JSON out as a PDF in well under a second:
`AY<year>/ITR_<form>_<ack-no>_from-json.pdf` (file kind `itr_form_json`, "ITR (from JSON)" in the
staff app). It has a header (form, AY, acknowledgement number, filing date, name, PAN), one section
per part of the return in the form's order, lists such as Schedule 112A as tables, and only filled-in
fields. Every page says it was generated from the JSON and is **not the portal's copy**; the ITR-V
stays the official acknowledgement. It works for every ITR form without per-form code. It is rebuilt
only when a new JSON is saved, and a JSON it cannot lay out is noted on the run without stopping it.

**Unchanged files are not stored twice.** Before saving, the file's SHA-256 is compared with every
version already in the folder. Identical → nothing written (`SavedFile.unchanged = True`, path of the
existing copy). Different → saved as a new version (`…_v2`, `…_v3`), old versions kept. The same
rule applies to AIS files.

### Which Claude: API key or Claude Code CLI

`--llm` (or `TAX_FETCH_LLM`) picks how the agent reaches Claude:

| Value | Uses | Notes |
|---|---|---|
| `api` | Anthropic Python SDK, `ANTHROPIC_API_KEY` | the way to run it for real (and in the app, phase 6) |
| `cli` | Claude Code `claude -p`, your Claude Code login | no API key needed; good for local development and the demo. All Claude Code tools are off (`--tools ""`), so it can only answer. About 5 s per call. |
| `auto` (default) | `api` if an API key is set, otherwise `cli` if `claude` is installed | |
| `none` | nothing | unexpected screens stop the run |

Both send the same redacted prompt and get back the same `Decision`, checked against the same schema.

## How it decides

| Situation | Handled by | What happens |
|---|---|---|
| Login, menus, known buttons | Playwright | fixed selectors from the portal README |
| OTP screen | Playwright | test OTP `123456`, or a person in human mode |
| Wrong password, locked account, wrong OTP, unknown PAN | Playwright | **stop, never retry** |
| "Too many requests", sent back to login | Playwright | stop |
| Unknown page or a popup blocking the page | Claude | sees redacted page text and a numbered list of clickable elements; answers "click N" or "unsure" |
| Claude unsure, picks a non-existent element or a blocked action (logout, pay, submit, …), no API key, more than 3 LLM calls | agent | stop with a screenshot |

Every stop raises `AgentStopped(code, message, screenshot)`. Screenshots go to
`backend/media/tax_fetch/_screens/` (git-ignored).

## What Claude sees

Only redacted text: PANs, masked PANs, names, amounts, long numbers, phones and emails are
replaced with `[PAN]`, `[NAME]`, `[AMOUNT]`, `[NUMBER]`, `[EMAIL]` (see `redact.py`). The
password is typed into the browser and never leaves it. Calls use `claude-opus-5-5` with
structured output (`Decision`) and server-side fallbacks enabled (`fallbacks="default"`), so a
declined request is retried on a fallback model; a refusal that still comes back becomes "unsure".

Settings (env): `TAX_PORTAL_URL`, `TAX_FETCH_HEADLESS`, `TAX_FETCH_OTP_MODE`, `TAX_FETCH_TEST_OTP`,
`TAX_FETCH_LLM_MODEL`, `TAX_FETCH_LLM_EFFORT`, `TAX_FETCH_SCREENSHOT_DIR`.

## Tests

```bash
cd backend && .venv/bin/python -m pytest -q
```

The portal tests use a scripted navigator in place of Claude (no API key needed) and are
skipped when the portal is not running.

## Phase 6: run queue, worker, run status, audit

Django app (`payroll.features.tax_fetch`, label `tax_fetch`) on PostgreSQL (`itr_agent`).

```bash
cd backend
.venv/bin/python manage.py migrate
.venv/bin/python manage.py seed_tax_customers --staff-user staff --staff-password '<choose one>'
.venv/bin/python manage.py runserver 127.0.0.1:8000     # the API
.venv/bin/python manage.py run_tax_fetch               # the worker (--once / --drain to exit)
```

Secrets live in `backend/.env` (git-ignored): `DJANGO_SECRET_KEY` and `TAX_FETCH_FERNET_KEY`, which
encrypts stored portal passwords. Losing the Fernet key means re-entering every password.

### Tables

| Model | Holds |
|---|---|
| `TaxCustomer` | PAN, name, **encrypted** password, consent (when, how, withdrawn), login block, last fetched |
| `FetchRun` | one run: kind, params, status, stage, who asked, timings, error, screenshot, summary |
| `RunStep` | every agent step as it happens (the run screen's live list) |
| `HumanRequest` | "Needs you": a CAPTCHA image or OTP prompt waiting for a person; the answer is wiped once used |
| `FiledReturn` | one row per filed ITR card (AY, form, filing date, ack no, status, run) |
| `FetchedFile` | one row per stored file: path, kind, size, SHA-256, `downloaded_at` (unchanged since), `last_confirmed_at` (last fetched); old versions keep their rows |
| `AuditEvent` | append-only: who did what, which file, its hash |

### Rules

- **Queue:** the worker takes the oldest queued run with `SELECT … FOR UPDATE SKIP LOCKED`, so a
  second worker could share the queue safely. One active run per taxpayer.
- **Status:** `queued → running (stage: logging in → opening → CAPTCHA → downloading → checking) → done`,
  or `stopped` (the agent stopped on purpose; `error_code` says why), or `failed` (unexpected error).
  A run waiting for a person shows `needs_you`.
- **No retry after a failed login:** `wrong_password`, `account_locked` or `unknown_pan` sets
  `login_blocked` on the customer. No new runs until someone updates the password.
- **Consent:** runs need recorded consent. Withdrawing it cancels queued runs and **deletes every stored
  file** for that taxpayer; deleting the customer does the same.
- **Files:** `media/` is never served by a URL. Signed-in users open files through
  `/api/tax-fetch/files/<id>/download/`, and each download is written to the audit log.
- **Worker crash:** on start, runs the same worker left `running` are marked `failed`
  (`worker_restarted`), never re-run silently.

### API (`/api/tax-fetch/`, signed-in users only)

| Method and path | Does |
|---|---|
| `GET/POST customers/` | list (with active run) / add a taxpayer (`pan`, `name`, `password`, `consent_note`) |
| `POST customers/<id>/password/` | update the portal password (clears a login block) |
| `POST customers/<id>/withdraw-consent/` · `DELETE customers/<id>/` | withdraw consent / remove (both delete files) |
| `GET/POST runs/` | list (`?customer=&status=&kind=`) / queue a run (`customer`, `kind`: `ais` + `fy`, or `filed_returns` + `years`) |
| `GET runs/<id>/` | status, stage, steps, files, and `waiting_for` when it needs a person |
| `GET needs-you/` · `GET needs-you/<id>/image/` · `POST needs-you/<id>/answer/` | the inbox, the CAPTCHA image, the answer |
| `GET filed-returns/?customer=` | filed returns with their files |
| `GET files/?customer=&kind=` · `GET files/<id>/download/` | file records / protected, audited download |
| `GET audit/?customer=&run=&action=` | the audit log |
