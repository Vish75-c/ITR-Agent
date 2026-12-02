"""Run the agent by hand.

    cd backend
    .venv/bin/python -m payroll.features.tax_fetch.cli fetch-ais --pan ABCDE1234F [--fy 2024-25]
    .venv/bin/python -m payroll.features.tax_fetch.cli fetch-returns --pan EFGPR7890P [--years N]
    .venv/bin/python -m payroll.features.tax_fetch.cli reach-ais --pan BCDPM5678L

Common flags: --headed (show the browser), --llm auto|api|cli|none, --no-llm,
--human-otp, --human-captcha (a person types the CAPTCHA), --ocr-captcha (Tesseract reads
the CAPTCHA image locally, free), --auto-captcha
(the Claude Code CLI reads the CAPTCHA image and the agent types it).

The password is read from TAX_FETCH_PASSWORD or asked for (never put it on the command line).
"""

import argparse
import getpass
import json
import os
import subprocess
import sys
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from .agent import TaxPortalAgent
from .config import AgentConfig, Credentials
from .errors import AgentStopped
from .navigator import make_navigator


def make_ask_human(config):
    def ask_human(kind, prompt, image):
        if image:
            folder = Path(config.screenshot_dir)
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / f"{datetime.now():%Y%m%d-%H%M%S}-{kind}.png"
            path.write_bytes(image)
            print(f"  [{kind}] image saved to {path}")
            if sys.platform == "darwin":
                subprocess.run(["open", str(path)], check=False)
        return input(f"  [{kind}] {prompt}: ").strip()
    return ask_human


def print_step(event):
    secs = f" ({event['seconds']}s)" if event["seconds"] is not None else ""
    print(f"  {event['status']:>8}  {event['step']:<10} {event['detail']}{secs}", flush=True)


def main(argv=None):
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--pan", required=True)
    common.add_argument("--portal-url", help="the (mock) e-filing website (default: $TAX_PORTAL_URL or localhost:8300)")
    common.add_argument("--headed", action="store_true", help="show the browser window")
    common.add_argument("--llm", choices=["auto", "api", "cli", "relay", "none"], default=None,
                        help="api = Anthropic SDK, cli = Claude Code CLI, auto = API key if set else CLI")
    common.add_argument("--no-llm", action="store_true", help="same as --llm none")
    common.add_argument("--human-otp", action="store_true", help="ask for the OTP instead of using the test OTP")
    common.add_argument("--human-captcha", action="store_true", help="a person types the CAPTCHA")
    common.add_argument("--auto-captcha", action="store_true",
                        help="read the CAPTCHA image with the Claude Code CLI and type it")
    common.add_argument("--ocr-captcha", action="store_true",
                        help="clean the CAPTCHA image and read it locally with Tesseract (free)")
    common.add_argument("--navigation", choices=["llm", "fixed"], default=None,
                        help="llm = Claude chooses every move to AIS / filed returns (default); fixed = known menu clicks")

    parser = argparse.ArgumentParser(prog="tax_fetch")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("reach-ais", parents=[common], help="log in and open the AIS page")
    fetch = sub.add_parser("fetch-ais", parents=[common], help="log in and download the AIS JSON")
    fetch.add_argument("--fy", help='one financial year, e.g. 2024-25 (default: every year)')
    returns = sub.add_parser("fetch-returns", parents=[common],
                             help="log in and download Form, Receipt and JSON for each filed return")
    returns.add_argument("--years", type=int, default=None,
                         help="newest N assessment years; default TAX_FETCH_RETURN_YEARS (3); 0 = every return")
    args = parser.parse_args(argv)

    password = os.environ.get("TAX_FETCH_PASSWORD") or getpass.getpass(f"Portal password for {args.pan}: ")
    config = AgentConfig()
    if args.portal_url:
        config.portal_url = args.portal_url.rstrip("/")
    if args.headed:
        config.headless = False
    if args.human_otp:
        config.otp_mode = "human"
    if args.human_captcha:
        config.captcha_mode = "human"
    if args.auto_captcha:
        config.captcha_mode = "auto"
    if args.ocr_captcha:
        config.captcha_mode = "ocr"
    if args.navigation:
        config.navigation = args.navigation
    kind = "none" if args.no_llm else (args.llm or config.llm)
    model = None if kind == "cli" and "TAX_FETCH_LLM_MODEL" not in os.environ else config.llm_model
    navigator = make_navigator(kind, model=model, effort=config.llm_effort)
    print(f"LLM: {type(navigator).__name__ if navigator else 'off'} · navigation: {config.navigation}")

    agent = TaxPortalAgent(config, navigator=navigator, on_step=print_step, ask_human=make_ask_human(config))
    result = {"pan": args.pan, "ok": False}
    try:
        with agent:
            agent.login(Credentials(args.pan.upper(), password))
            if args.command == "reach-ais":
                agent.open_ais()
                result["reached"] = "ais"
            elif args.command == "fetch-ais":
                fetched = agent.fetch_ais_all(args.fy)
                result["files"] = [asdict(f) for f in fetched.files]
                result["summary"] = {"years": fetched.years, "failed": fetched.failed}
            else:
                fetched = agent.fetch_filed_returns(args.years)
                result["returns"] = fetched.returns
                result["files"] = [{"period": f.period, "kind": f.kind, "path": f.path, "size": f.size,
                                    "sha256": f.sha256, "unchanged": f.unchanged} for f in fetched.files]
                result["summary"] = {"years": fetched.years, "files": len(fetched.files),
                                     "new": len(fetched.new_files),
                                     "unchanged": len(fetched.files) - len(fetched.new_files)}
            result["ok"] = True
    except AgentStopped as e:
        result.update(stopped=e.code, message=e.message, screenshot=e.screenshot)
    result["llm_calls"] = agent.llm_steps
    print(json.dumps(result, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
