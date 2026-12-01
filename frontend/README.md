# ITR Agent: staff app

React + Vite app for the tax-fetch feature. Screens live in `src/features/tax_fetch/`.

```bash
npm install
npm run dev        # http://localhost:5173, /api is proxied to Django on :8000
```

Needs the Django API (`backend/manage.py runserver 127.0.0.1:8000`), the worker
(`backend/manage.py run_tax_fetch`) and the mock portal (`mock_tax_portal/start.sh`).
Sign in with a Django user (for example the one made by `seed_tax_customers --staff-user`).

| Screen | Route | Shows |
|---|---|---|
| Tax customers | `/customers` | PAN, name, last fetched, state (ready, run in progress, login blocked, no consent), **Fetch AIS** / **Fetch filed returns**, add customer with consent |
| Customer | `/customers/:id` | tabs: **AIS** (tables and totals per FY), **Filed returns** (one row per year, open ITR / ITR-V / JSON), **Runs**, **Account** (update password, withdraw consent) |
| Run | `/runs/:id` | live stages (Queued → Logging in → Opening → CAPTCHA → Downloading → Checking → Done) with time per stage, step log, LLM steps marked, a CAPTCHA answer box when the run needs you, screenshot when it stops, files fetched |
| Runs | `/runs` | every run, newest first |
| Needs you | `/needs-you` | CAPTCHAs / OTPs waiting for a person (count shown in the nav) |
| Audit log | `/audit` | who did what, which file, its hash; filter by action or PAN |

Sign-in uses Django sessions. The app sends the `csrftoken` cookie back as `X-CSRFToken`.
Files open through `/api/tax-fetch/files/<id>/download/`, which needs a signed-in user and is logged.
