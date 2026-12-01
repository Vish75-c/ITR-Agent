# Docker worker: AIS without a visible browser

Runs the tax-fetch worker (`manage.py run_tax_fetch`) in a Linux container where Chromium is
a **normal, non-headless** browser drawing to a virtual screen (Xvfb). AIS and filed returns
download with **no window on the Mac**, and the same image runs on a production Linux server.

**Why:** the AIS site (`ais.insight.gov.in`) refuses headless Chrome — the tab lands on
`/portal/access` and closes. A visible Chrome gets through; Docker + Xvfb makes it visible to
the portal but invisible to you. Filed returns stay on the e-Filing site and already work
headless, so they are unaffected.

Everything else — the mock portal, Django API, staff app, and PostgreSQL — keeps running on
the host exactly as before. Only the worker moves into the container.

## One-time setup

1. **Install Docker Desktop for Mac** (Apple Silicon). Needs an admin password. _(You.)_
2. **Give the worker a PostgreSQL login.** The dev DB uses trust auth on localhost only, which
   a container can't reach. This adds one password-protected role, reachable only from Docker's
   subnet, and writes `docker/.env.docker`:
   ```bash
   ./docker/setup-postgres.sh      # review it first; it edits pg config and restarts Postgres
   ```
3. **Unattended LLM navigation (recommended).** The LLM finds its way on any screen the
   fixed route doesn't recognise (e.g. the AIS statement view). In the container the default
   `relay` mode is dead — nothing is watching `.run/llm_relay` — so give it one of these in
   `docker/.env.docker`:

   **Claude Code CLI — uses your Claude subscription, no API key (preferred).** Generate a
   long-lived token on the **host** once, then paste it in:
   ```bash
   claude setup-token            # on the Mac; prints a token starting sk-ant-oat...
   ```
   ```
   # docker/.env.docker
   TAX_FETCH_LLM=cli
   CLAUDE_CODE_OAUTH_TOKEN=sk-ant-oat...
   ```
   The image already bundles Node + the `claude` CLI; the token is read at run time (never
   baked into the image). Keep the file private: `chmod 600 docker/.env.docker`.

   **Or an API key:**
   ```
   TAX_FETCH_LLM=api
   ANTHROPIC_API_KEY=sk-ant-...
   ```

## Run

```bash
TAX_FETCH_WORKER=docker ./start.sh     # starts the host stack + the worker container
./stop.sh                              # stops everything; the container stops gracefully
```

Or drive the container directly:

```bash
docker compose up -d --build worker    # build + start
docker compose logs -f worker          # follow its output
docker compose stop worker             # graceful stop (finishes the run in progress first)
```

Queue a fetch from the staff app as usual; the container picks it up. Files land in
`backend/media/`, where the staff app reads them. A CAPTCHA or OTP still goes to the **Needs
you** inbox.

## On a Linux server

The same image runs unchanged. Differences from the Mac:
- **Chrome runs natively** on Linux amd64 — no emulation. Build the image there as-is.
- **PostgreSQL** is usually a managed/remote DB: set `PGHOST`/`PGUSER`/`PGPASSWORD` in
  `docker/.env.docker` to point at it instead of `host.docker.internal` (the `extra_hosts`
  entry keeps that name resolvable if you still use a host-local DB).
- Run one test fetch from the server before going live: a datacenter IP may be treated more
  strictly by the portal than a home/office line.

## Browser note (Chromium vs Chrome)

The image ships Playwright's bundled **Chromium** (native arm64, fast). Only Google Chrome has
been confirmed to pass AIS so far (run 56). If AIS refuses Chromium from the container, the
fallback is Google Chrome under emulation (amd64 via Rosetta, 2–3× slower) — the launch code
already prefers the `chrome` channel and falls back to Chromium automatically, so installing
Chrome in the image is enough to switch. On a Linux amd64 server this is moot.

## How it hangs together

- `Dockerfile` — Playwright Python base (Chromium + system libs + fonts, multi-arch) + Xvfb.
- `entrypoint.sh` — starts Xvfb, then `exec`s the worker so `docker stop` reaches its own
  SIGTERM handler and it finishes the run in progress.
- `docker-compose.yml` — one `worker` service: `shm_size: 1gb` (Chromium crashes on Docker's
  64 MB default), `init: true` (reaps Chromium zombies), `stop_grace_period: 45s`, bind mounts
  for `media/` and `.run/`, `extra_hosts` for `host.docker.internal`.
- `setup-postgres.sh` — the password-protected role + `pg_hba`/`listen_addresses` edits.
- The container sets `TAX_FETCH_HEADLESS=false` and `TAX_FETCH_NO_SANDBOX=1` (Chromium needs
  `--no-sandbox` to start as root in a container; this flag is off on a normal host launch).

## What changed from the original plan

Implemented as planned (steps 2–8, 10), with these additions found while building:

- **`--no-sandbox` (new).** The plan didn't mention it, but Chromium won't start as root in a
  container without it. Added an env-gated `TAX_FETCH_NO_SANDBOX` (default off, so host runs
  are unchanged) rather than hard-coding the flag.
- **`extra_hosts: host-gateway` (new).** `host.docker.internal` only resolves out-of-the-box on
  Docker Desktop. This line makes it resolve on a Linux server too, so the plan's
  `PGHOST=host.docker.internal` works in both places.
- **`init: true` + `stop_grace_period` (new).** Needed for the plan's "stop gracefully so a run
  in progress finishes" to actually hold, and to reap Chromium's child processes.
- **Container DB creds live in `docker/.env.docker`, not `backend/.env` (refinement).** Putting
  a password-protected user into the shared `.env` would break the host stack, which uses trust
  auth over the local socket.
- **Base image = Playwright's Python image (refinement).** Simpler and more reliable than
  hand-installing a browser + all its libraries on Debian; it's multi-arch and already has
  fonts. The plan's "Python 3, requirements, browser, Xvfb, fonts" is satisfied.

Still requires you: installing Docker (step 1), and the real-portal tests (step 9) — real
credentials against the live portal, which can't be run from here.
