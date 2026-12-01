# TaxDesk (mock)

A practice e-filing portal for the AIS Fetch Agent project (see `../docs/AIS-Fetch-Agent-Plan.pdf`).
It is **not** a government website. Every taxpayer, PAN and amount is made up.

| Part | Stack | Port |
|---|---|---|
| `frontend/` | React 19 + Vite + React Router | http://localhost:8300 |
| `backend/` | Flask JSON API | http://127.0.0.1:8301 (reached through the Vite proxy at `/api`) |

## Run

```bash
./start.sh     # creates venv, installs deps, starts both servers
./stop.sh
```

Then open http://localhost:8300/login. Logs go to `.run/`.

A second copy side by side (to try the agent on another "website"):

```bash
(cd backend && API_PORT=8311 .venv/bin/python app.py) &
(cd frontend && TAXDESK_PORT=8310 TAXDESK_API=http://127.0.0.1:8311 npx vite) &
# then add customers with portal website http://localhost:8310 in the staff app
```

## Test accounts

All passwords: `Test@1234`.

| PAN | Name | Special |
|---|---|---|
| ABCDE1234F | Aarav Sharma | – |
| BCDPM5678L | Priya Menon | notice popup after login |
| CDEPK9012M | Rohan Kapoor | OTP step (`123456`) |
| DEFPN3456N | Ananya Nair | notice popup, 2 filed years |
| EFGPR7890P | Vikram Reddy | – |
| FGHPJ2345Q | Meera Joshi | – |

Data lives in `backend/data/taxpayers.json` (AIS for FY 2023-24 to 2025-26 and filed ITRs for
AY 2024-25 to 2026-27). Regenerate it with `backend/.venv/bin/python backend/scripts/generate_data.py`.

## Phase 1 features

- Login: PAN → confirm secure access message → password → OTP (for one user).
- Dashboard: filing status, AIS card, recent filings, and a top menu
  *e-File → Income Tax Returns → View Filed Returns* and *AIS*.
- Session expires after 15 minutes idle.
- Account locks after 3 wrong passwords (clears after `LOCKOUT_MINUTES` or an API restart).
- Rate limit: more than 60 API requests in 10 s from one IP gives a "Too many requests" screen.
- Surprise notice popup for some users, to give the agent's LLM an unexpected screen.

## Phase 2 features: AIS

- **AIS page** (`/ais`): financial year dropdown, totals, salary / interest / dividend tables.
- **Download ▾ → JSON or PDF** opens a CAPTCHA popup (image, text box, Refresh, Cancel / Proceed).
  The right answer starts a browser download of `AIS_<PAN>_<FY>.json` (or `.pdf`).
- Each CAPTCHA is single use and expires after 2 minutes; a wrong answer loads a new one.
  Answers stay in server memory, never in the session cookie.
- After the CAPTCHA, the file comes from a one-time link (`/api/files/<token>`, 60 s).

| `CAPTCHA_MODE` | Behaviour |
|---|---|
| `test` (default) | The fixed test answer `TEST01` is accepted (like the test keys real CAPTCHA services give site owners). The image text also works. |
| `human` | Only the text in the image works, so a person has to type it. |
| `off` | No CAPTCHA; Download starts the file straight away. |

Change it in `.env`, then `./stop.sh && ./start.sh`.

## Phase 3 features: View Filed Returns

- **e-File → Income Tax Returns → View Filed Returns** (`/efile/income-tax-returns/filed`):
  one card per assessment year, newest first, with ITR form, filing type, filing date,
  acknowledgement number and status.
- Three buttons per card:

| Button | File | Contents |
|---|---|---|
| Download Form | `ITR_<form>_<ack-no>.pdf` | the filed return: income and tax |
| Download Receipt | `ITR-V_<ack-no>.pdf` | the acknowledgement |
| Download JSON | `ITR_<form>_<ack-no>.json` | the filed return as data |

- Each file contains the PAN and acknowledgement number, so the agent can check it against its card.
- `FILED_RETURN_CAPTCHA` picks which of these ask for a CAPTCHA: `json` (default, only Download JSON),
  `all`, or `none`. `CAPTCHA_MODE=off` turns them all off.

Settings are in `.env` (copied from `.env.example` on first start).

## Hooks for the agent

- `<body data-page="…">` names the current screen: `login-pan`, `login-password`, `login-otp`,
  `dashboard`, `ais`, `filed-returns`, `profile`, `account-locked`, `too-many-requests`, `not-found`.
- Stable ids on the controls the agent uses: `#pan`, `#pan-continue`, `#secure-message-confirm`,
  `#password`, `#login-button`, `#otp`, `#otp-continue`, `#notice-modal`, `#notice-later`,
  `#nav-efile`, `#nav-efile-itr`, `#nav-view-filed-returns`, `#nav-ais`, `#dashboard-ais-button`, `#logout-button`.
- AIS page: `#ais-fy-select`, `#ais-download`, `#ais-download-json`, `#ais-download-pdf`, `#ais-download-status`.
- Filed returns: each card is `.return-card` / `#return-<AY>` with `data-ay`, `data-ack`, `data-form`;
  fields are `[data-field=assessment-year|itr-form|filing-type|filing-date|ack-no|status]`;
  buttons are `#download-form-<ack>`, `#download-receipt-<ack>`, `#download-json-<ack>`;
  status message `#returns-download-status`.
- CAPTCHA popup: `#captcha-modal`, `#captcha-image`, `#captcha-input`, `#captcha-refresh`, `#captcha-cancel`,
  `#captcha-proceed`, `#captcha-error`.

## Tests

```bash
cd backend && .venv/bin/python -m pytest -q
```
