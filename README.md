# AIS Fetch Agent

An agent that logs in to an income-tax portal, finds the Annual Information Statement (AIS)
and previous years' filed returns, gets past a CAPTCHA-protected download, and saves and
checks the files without a person stepping in. All of it runs against **TaxDesk (mock)**, a
practice portal built for this project. No real taxpayer accounts, passwords or government
systems are used. The plan is in [docs/AIS-Fetch-Agent-Plan.pdf](docs/AIS-Fetch-Agent-Plan.pdf).

## Run it

Needs Python 3, Node.js and a running PostgreSQL (`brew services start postgresql@17`).

```bash
./start.sh     # first run sets everything up; prints the URLs and the staff login
./stop.sh      # stops everything (the worker finishes the run in progress first)
./test.sh      # every test suite (add --no-e2e to skip the browser test)
```

| What | Where |
|---|---|
| Staff app | http://localhost:5173 (user `staff`; first-run password in `.run/staff_password`) |
| Mock portal | http://localhost:8300/login (any test PAN, password `Test@1234`) |
| Django API / admin | http://127.0.0.1:8000/api/tax-fetch/ · http://127.0.0.1:8000/admin/ |
| Logs | `.run/*.log` |

## How it fits together

```
 Staff app (React, :5173) ──/api──▶ Django + DRF (:8000) ◀──▶ PostgreSQL (runs, steps, files, audit)
                                          ▲
                                          │ picks queued runs one at a time
                                  Worker (manage.py run_tax_fetch)
                                          │ Playwright, fresh browser per run
                                          ▼
                          TaxDesk (mock) portal (React :8300 → Flask API :8301)
                                          │ every navigation move: redacted text + on-screen buttons
                                          ▼
                               Claude (API key, or Claude Code CLI)
```

| Part | Folder | Notes |
|---|---|---|
| Mock portal | [mock_tax_portal/](mock_tax_portal/) | login (PAN → secure message → password → OTP), dashboard, AIS page, View Filed Returns, CAPTCHA, lockout, rate limit, 15-min session, surprise notice popup |
| Agent | [backend/payroll/features/tax_fetch/](backend/payroll/features/tax_fetch/) | Claude chooses every move to the AIS page and View Filed Returns (`TAX_FETCH_NAVIGATION=llm`, or `fixed` for known menu clicks); Playwright does login, downloads and CAPTCHA; files checked and stored with SHA-256 |
| Queue, worker, API | same folder | Django app on PostgreSQL; one active run per taxpayer; audit log |
| Staff app | [frontend/](frontend/) | customers, live run screen, AIS and filed-returns views, "Needs you" inbox, audit log |

Each folder's README has the details.

## Several portal websites

Each tax customer belongs to one portal website, and the agent launches on that site. Add customer
takes only **Portal website**, **PAN** and **password**; **Add & fetch AIS** / **Add & fetch filed returns**
start the agent immediately. The taxpayer's **name is read from the portal** after the agent logs in
(audited as `name_from_portal`).

**Consent** is not asked for by default, because the mock portals hold fictional accounts (the record
says so: "Not required: fictional test account on a mock portal"). A real deployment must set
`TAX_FETCH_REQUIRE_CONSENT=1` in `backend/.env`: the form then asks how consent was given, and no run
starts without it (Digital Personal Data Protection Act, 2023). The same PAN can exist on several websites (one customer per
PAN + website), each with its own password and its own files:

- local portal (`TAX_PORTAL_URL`, default `http://localhost:8300`): `backend/media/tax_fetch/<PAN>/…`
- any other website: `backend/media/tax_fetch/portals/<host>/<PAN>/…`

A customer's website can be changed on their **Account** tab (audited). Every run records the
website it went to. From the command line: `cli.py fetch-ais --pan … --portal-url https://…`.

The websites must run this mock portal (or keep its page markers and element ids): Claude picks
the route, but login, the download buttons and the CAPTCHA popup are found by their ids. The agent
types the taxpayer's password into the site you give, so only add websites you control.

## Demo script (from the plan)

1. **The portal by hand:** open http://localhost:8300/login, log in as `ABCDE1234F`, go to AIS,
   click Download → JSON and show the CAPTCHA blocking the download.
2. **Fetch AIS:** in the staff app, click **Fetch AIS** for Aarav Sharma and watch the stages complete.
3. **The result:** **Open AIS view** shows salary/TDS by employer, interest and dividends with
   totals; the file is in `backend/media/tax_fetch/ABCDE1234F/FY…/`.
4. **Fetch filed returns** for Priya Menon: the agent goes e-File → Income Tax Returns → View Filed
   Returns and saves each year's ITR, ITR-V and JSON. Run it again: everything is "unchanged".
5. **A person types the CAPTCHA:** stop, then start with `TAX_FETCH_CAPTCHA_MODE=human ./start.sh`;
   fetch for anyone; the run waits in **Needs you** until you type the characters.
6. **The LLM finds the way:** every run's steps show the **LLM** moves: for Priya Menon it first
   closes the surprise notice, then picks the route to AIS or View Filed Returns.
7. **Close with how a real deployment would work** (below).

## Running the worker in Docker (AIS with no visible browser)

The live AIS site refuses headless Chrome. Running the worker in a Linux container with a
non-headless Chromium drawing to a virtual screen (Xvfb) gets AIS downloads through with **no
window on the Mac**, and the same image runs on a production server. The host stack (mock
portal, API, staff app, PostgreSQL) is unchanged — only the worker moves into the container.

```bash
./docker/setup-postgres.sh             # one-time: a Postgres login the container can use
TAX_FETCH_WORKER=docker ./start.sh     # run the worker in Docker instead of locally
```

Full setup, server notes and the Chromium/Chrome fallback are in
[docker/README.md](docker/README.md). Needs Docker Desktop installed first.

## Moving to the real portal

The real income-tax portal uses CAPTCHA and OTP to make sure a person is present. A real
deployment must **not** solve these automatically. Two legitimate options:

- **Human-in-the-loop:** the same agent, with every CAPTCHA and OTP going to a staff member's
  **Needs you** inbox (already built: `TAX_FETCH_CAPTCHA_MODE=human`, `TAX_FETCH_OTP_MODE=human`).
- **ERI API (preferred):** registered e-Return Intermediaries use the Income Tax Department's
  official API. The taxpayer gives consent once by OTP; data comes by API with no passwords or CAPTCHAs.

Either way: record consent (Digital Personal Data Protection Act, 2023), keep passwords encrypted
and never retry an account after a failed login. All three are done here.

## Safety built in

- Portal passwords are Fernet-encrypted at rest (`TAX_FETCH_FERNET_KEY` in `backend/.env`) and only
  ever typed into the browser; they never reach the LLM or a log.
- The LLM sees redacted page text (PAN, names, amounts, numbers, emails replaced) and may only
  pick one of the buttons on screen; logout, pay, submit and similar are refused.
- A wrong password or lockout blocks that customer until someone updates the password.
- With `TAX_FETCH_REQUIRE_CONSENT=1` consent is required to run; withdrawing it (any mode) deletes
  every stored file for the taxpayer.
- `media/` is git-ignored, not served by any URL, folders `0700` and files `0600`; files open
  through a signed-in, audited download link.
- The audit log is append-only.
