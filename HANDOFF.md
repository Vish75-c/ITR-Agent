# ITR-Agent — session handoff

Handoff for the next Claude Code session continuing this work. Written 2026-12-03.

## What this project is
Agent that logs into the Indian income-tax e-Filing portal, fetches a taxpayer's **AIS**
(Annual Information Statement) and **filed ITRs**, solves the CAPTCHA-protected downloads, and
stores/checks the files. Runs against the **live portal** (`incometax.gov.in` / `ais.insight.gov.in`)
and a bundled **mock portal** for tests. Architecture is in the top-level `README.md`.

Stack: Django + DRF API (`backend/`), React staff app (`frontend/`), Flask+React mock portal
(`mock_tax_portal/`), Playwright worker. **The live portal only works from the Docker worker**
(non-headless Chromium on Xvfb); the Mac-local worker fails on it (`browser_error`).

## How to run
```bash
TAX_FETCH_WORKER=docker ./start.sh      # ALWAYS use this — plain ./start.sh starts a Mac worker that
                                        # cannot do the live portal
./stop.sh
cd backend && .venv/bin/python -m pytest payroll/features/tax_fetch/tests/ -q   # full suite ~18 min
```
Gotchas:
- Django API runs with `--noreload`, so **backend code changes need a restart** to take effect.
- The **Docker worker must be rebuilt** after backend code changes: `docker compose up -d --build worker`.
- Mock portal must be running for most tests (`test_real_portal.py` tests a *fake* live site via
  request interception — no real portal needed; `test_agent_portal.py` / `test_queue_api.py` need
  the mock at `localhost:8300`).
- Live-portal runs go to the Docker worker; watch `docker compose logs -f worker`.

## What was built this session (all working)
1. **Tesseract OCR CAPTCHA** (`captcha_ocr.py`, `TAX_FETCH_CAPTCHA_MODE=ocr`) — free local CAPTCHA
   reader; falls back to a person. On the live portal the CAPTCHA goes to the "Needs you" inbox.
2. **Filed returns = Receipt + JSON, ITR PDF built from the JSON in-memory** (`itr_pdf.py`, reportlab).
   Skips the portal's ~90s official Form PDF. New file kind `itr_form_json` ("ITR (from JSON)").
   Default `TAX_FETCH_RETURN_DOCS=receipt,json`, `TAX_FETCH_RETURN_FORM_FROM_JSON=1`.
3. **AIS = PDF (latest 3 yrs), JSON fallback when PDF "too large"** (`TAX_FETCH_AIS_DOCS=pdf`,
   `TAX_FETCH_AIS_JSON_IF_PDF_TOO_LARGE=1`, `TAX_FETCH_AIS_YEARS=3`). PDF needs no CAPTCHA; the JSON
   fallback does. Detects the portal's "too large" and "queued to Activity History" messages fast
   (`ais_pdf_too_large`, `ais_queued`) instead of waiting 3 min. `download_error(tab, fmt)` ignores a
   stale PDF error while fetching JSON (see run #105 fix).
4. **Combined run** `kind="both"` — one login fetches AIS then returns in the same session
   (`worker._fetch_both`). Staff-app button "Fetch AIS + returns". Not literally parallel (portal is
   single-session / dual-login kills the other), but saves the second login.
5. **AIS speedup** — the year-selector step polls for the control instead of waiting for network-idle
   (`open_ais_statement`, `show_ais_tab`). ~23s → ~16s.
6. **Deterministic default + 3-tier navigation + PII guard** (see below).

Measured timings are in the published benchmark: https://claude.ai/artifact/Jgb5EZkAGTSFYugk5VdgvT
Typical combined run on a normal account ≈ **72–88s, 0 LLM calls**.

## The 3-tier navigation plan (the current focus)
User wants: **(1) deterministic first** (these portals rarely change HTML); **(2) LLM+Playwright
relocate** when a fixed selector can't find a changed element; **(3) LLM decides the next move**
when both fail. **No personal info ever reaches the LLM.**

Progress against the 6-phase plan:
- **Phase 1 — deterministic default: DONE.** `TAX_FETCH_NAVIGATION=fixed` is now the default in
  `config.py`, `settings.py`, `worker.py`, `.env`. Validated live (74s, 0 LLM calls).
- **Phase 2 — harden Tier 1 selectors: FIRST PASS DONE.** Login buttons were the brittle spot.
  Added `click_advance()` (`real_portal.py`) — matches Continue/Proceed/Next/Submit/Login/… across
  buttons/links/submit inputs, then presses Enter in the field. Used for the PAN→password Continue,
  secure-access Continue, and dual-login "Login Here" (`LOGIN_HERE_RE`). Test:
  `test_login_survives_a_renamed_continue_button_deterministically`. Audit found the rest already
  resilient (PAN fallback list, generic password/checkbox, text-regex menu nav, JS semantic tagging).
- **Phase 3 — Tier 2 targeted single-shot "relocate": NOT STARTED.** This is the main remaining work.
  Idea: when a fixed selector fails, first ask the LLM ONE narrow question ("which on-screen control
  is `<goal>`?") returning one element to click, BEFORE the full `_llm_assist` decision loop. Cheaper,
  more predictable. Wire it into the live-portal fallbacks (the `assist=self._llm_assist` call sites).
- **Phase 4 — Tier 3 decision loop: ALREADY EXISTS** as `_llm_assist`/`_llm_step`; just formalize it
  as the explicit 3rd tier after the relocate step.
- **Phase 5 — safety + observability: DONE.** PII guard `_guard_llm_payload` in `agent.py` scans
  everything bound for the LLM (page text, elements, options, history, tabs) for identity (PAN, email,
  Aadhaar, the taxpayer's name/PAN via `redact.scan_for_pii`); re-redacts anything redaction missed;
  **stops the run (`pii_guard`)** if it still can't be cleaned. Per-run telemetry
  `summary["nav"] = {mode, llm_calls, pii_scrubs, deterministic}`. Drift warning logged when the LLM
  fallback fires. Tests in `test_redact_and_navigator.py`.
- **Phase 6 — escalation tests: PARTLY DONE.** Renamed-button tests exist; still need a
  "reordered flow" test (fixed route fails → Tier 2/3 handles it, asserting 0 PII leak).

## Current git / test state
- Committed: `7cf23a2 DeterministicAndLLMguardrails` (Phases 1 + 5).
- **Uncommitted** (Phase 2 + test fixes): `real_portal.py`, `tests/test_real_portal.py`,
  `tests/test_queue_api.py`.
- **2 tests were failing** in the full suite, both from the Phase 5 `summary["nav"]` key and the
  Phase 1 navigation-default change — NOT code bugs. **Fixes are already applied** to
  `test_queue_api.py` but NOT yet re-verified:
  - `test_worker_filed_returns_twice` — now strips the `nav` key before the exact-summary compare.
  - `test_worker_popup_with_llm` — now passes `navigation="llm"` explicitly (default is `fixed` now).
  - **FIRST STEP for the next session:** run these two to confirm green, then commit Phase 2:
    ```bash
    cd backend && .venv/bin/python -m pytest \
      "payroll/features/tax_fetch/tests/test_queue_api.py::test_worker_filed_returns_twice" \
      "payroll/features/tax_fetch/tests/test_queue_api.py::test_worker_popup_with_llm" -q
    ```

## Remaining work, in priority order
1. Verify the 2 test fixes above, then commit the Phase 2 changes.
2. **Phase 3** — build the single-shot relocate step (the real remaining feature).
3. Phase 6 — add the reordered-flow escalation test.
4. (Optional, separate feature) **Activity History retrieval**: very large accounts (e.g. Akshay
   Verma / PAN AQHPV3352M) have AIS years the portal refuses to serve immediately in any format and
   queues to its "Activity History" page (`ais_queued`). Fetching those needs a new flow: read the
   Reference ID, go to Activity History, poll until ready, download. The alternative is the ERI API
   (the real long-term fix — data by API, no browser/CAPTCHA). Not built.

## Key files
- `backend/payroll/features/tax_fetch/agent.py` — orchestration; `_llm_step`, `_llm_assist`,
  `_guard_llm_payload`, `fetch_ais_all`, `fetch_filed_returns`, `_fetch_ais_docs` (PDF→JSON fallback).
- `.../real_portal.py` — live-portal Playwright (login, menus, AIS, returns, downloads, CAPTCHA,
  `click_advance`, `download_error/download_queued`, `open_ais_statement`).
- `.../itr_pdf.py` — builds the ITR PDF from the filed JSON.
- `.../captcha_ocr.py` — Tesseract CAPTCHA reader.
- `.../redact.py` — `redact()` + `scan_for_pii()` (the PII guard's scanner).
- `.../worker.py` — run executor; `_fetch_both`, nav telemetry, `RunExecutor` (DB marshalled via a
  single-thread pool, so multi-thread DB writes are safe).
- `.../config.py` + `backend/config/settings.py` — all `TAX_FETCH_*` settings and defaults.
- Tests: `.../tests/test_real_portal.py` (fake live portal), `test_agent_portal.py` (mock),
  `test_queue_api.py` (worker/queue), `test_itr_pdf.py`, `test_redact_and_navigator.py`,
  `test_captcha_ocr.py`.

## Notes / gotchas for the next session
- A test account **AQHPV3352M (Akshay Verma)** is the pathological large account — use it to test the
  too-large/queued paths, but it will NOT fully fetch (2 of 3 AIS years defer to Activity History).
  Use **ARJPM2891F (Bappa Mondal)** or **BEPPC2191Q (Jayshree)** for clean full runs.
- All stored customer data was wiped earlier at the user's request; customers keep only PAN +
  password + portal + consent. Fetches start fresh.
- Live-portal CAPTCHAs go to the staff app "Needs you" page; the human-answer timeout is 300s
  (`TAX_FETCH_CAPTCHA_TIMEOUT`).
- Do NOT touch git unless asked — the user commits themselves.
