# Tax-fetch worker: runs `manage.py run_tax_fetch` inside a Linux container with a
# NON-headless Chromium drawing to a virtual screen (Xvfb). The AIS site refuses headless
# Chrome; a visible browser drawing to Xvfb gets through, with no window on the host. The
# same image runs unchanged on a Linux server.
#
# Base: Playwright's official Python image, which already carries Chromium plus every system
# library and font the browser needs, for both arm64 and amd64. Pinned to the Playwright
# version in requirements.txt so the bundled browser matches the Playwright client.
FROM mcr.microsoft.com/playwright/python:v1.65.2-noble

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    DEBIAN_FRONTEND=noninteractive \
    DISPLAY=:99

# Xvfb (the virtual screen) + xdpyinfo (readiness check) + a base font. Most browser
# libraries are already in the Playwright base image. tesseract-ocr reads CAPTCHAs locally
# in TAX_FETCH_CAPTCHA_MODE=ocr.
RUN apt-get update \
 && apt-get install -y --no-install-recommends xvfb x11-utils fonts-liberation curl ca-certificates gnupg \
    tesseract-ocr \
 && rm -rf /var/lib/apt/lists/*

# Node.js + the Claude Code CLI, so the worker can navigate via `claude -p`
# (TAX_FETCH_LLM=cli) using a long-lived OAuth token instead of an API key. The base
# Playwright *python* image ships no Node, so install it here. DISABLE_AUTOUPDATER keeps
# the pinned CLI from rewriting itself at run time.
ENV DISABLE_AUTOUPDATER=1 \
    CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1
RUN curl -fsSL https://deb.nodesource.com/setup_20.x | bash - \
 && apt-get install -y --no-install-recommends nodejs \
 && npm install -g @anthropic-ai/claude-code \
 && npm cache clean --force \
 && rm -rf /var/lib/apt/lists/* \
 && claude --version

WORKDIR /app/backend

# Python deps first so the layer is cached unless requirements change.
COPY backend/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt \
 && python -m playwright install chromium

# App code. Secrets (backend/.env) and downloads (media/) are provided at run time via
# env_file and bind mounts — never baked into the image (see .dockerignore).
COPY backend/ /app/backend/

COPY docker/entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod +x /usr/local/bin/entrypoint.sh

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
