"""LLM navigation: ask which visible element moves toward the goal (the AIS page or
View Filed Returns).

In the default "llm" navigation mode the LLM chooses every move after login; in "fixed"
mode it is asked only on screens the script does not recognise.

The model never sees the password or raw personal data: it gets redacted page text,
a numbered list of the controls actually on screen (and the open tabs) and its own earlier
moves. It picks one move: click / hover / choose a dropdown option / scroll / close a popup /
go back / switch tab, or says the goal is done, or that it is unsure. It never types. The
agent checks every move first and refuses irreversible ones (logout, pay, file, e-verify, ...).
"""

from dataclasses import dataclass
from typing import Literal, Optional, Protocol

from pydantic import BaseModel, Field


@dataclass
class Element:
    ref: int
    role: str
    text: str
    opens_menu: bool = False     # aria-haspopup: choosing it opens a submenu (hovered, not clicked)
    menu_open: bool = False      # aria-expanded: that submenu is already showing
    options: tuple = ()          # a dropdown's option texts

    def describe(self):
        note = " (menu, already open)" if self.menu_open else " (opens a menu)" if self.opens_menu else ""
        opts = f" — options: {' | '.join(self.options)}" if self.options else ""
        return f"[{self.ref}] {self.role}{note}: {self.text}{opts}"


ACTIONS = ("click", "hover", "select", "scroll", "close_popup", "back", "switch_tab", "done", "unsure")


class Decision(BaseModel):
    action: Literal["click", "hover", "select", "scroll", "close_popup", "back", "switch_tab", "done", "unsure"]
    element: Optional[int] = Field(None, description="ref of the element (click / hover / select), or the tab "
                                                     "number (switch_tab); null otherwise")
    option: Optional[str] = Field(None, description="select: the visible text of the option to choose; "
                                                    "scroll: 'down' or 'up'")
    reason: str = Field(description="one short sentence")


class Navigator(Protocol):
    def decide(self, goal: str, page_text: str, elements: list[Element], history: list[str] = (),
               tabs: list[str] = ()) -> Decision: ...

    # Optional (Tier 2): one control for `goal`, or unsure. Navigators without it skip Tier 2.
    def locate(self, goal: str, page_text: str, elements: list[Element]) -> Decision: ...


SYSTEM_PROMPT = """You steer a browser automation agent through an income-tax e-filing portal. \
The agent reaches the page, control or download named in the goal and asks you for every move \
on the way; after each move it checks the page itself.

Each turn you get the goal, the visible page text (personal data replaced with placeholders \
like [PAN], [NAME] or [AMOUNT]), the numbered controls on screen, the open browser tabs, and \
your earlier moves (with what the agent observed after them).

Choose ONE move:
- click N: press control N (button, link, tab, menu item, checkbox, radio).
- hover N: point at control N, for menus that open on hover.
- select N with option "<visible text>": choose an option in dropdown N.
- scroll with option "down" or "up": when what you need may be further down or up the page.
- close_popup: press Escape to close a popup or banner that blocks the page.
- back: go back one page, if you went the wrong way.
- switch_tab N: work in open tab N instead.
- done: the goal is reached on the current screen (the agent will verify it).
- unsure: nothing on screen helps, the screen is an error, or you would need information you \
do not have.

Controls marked "(opens a menu)" open a submenu; after you choose one, the next turn lists its \
items. Do not choose a menu marked "already open" again: pick an item inside it. Prefer \
"remind me later" / "close" over following a popup elsewhere. You never type text: logging in, \
OTPs and CAPTCHAs are handled by the agent and a person. Never choose anything that logs out, \
e-verifies, submits or files a return, pays, deletes, or changes account details or passwords; \
the agent refuses those moves."""


# --------------------------------------------- Tier 2: single-shot "relocate"
# The fixed route knew what control it wanted but its selector missed (the portal renamed or
# moved it). One narrow question -- "which control on screen is this?" -- answered with one
# element, before the open-ended decision loop. Cheaper and more predictable: no scrolling,
# going back, switching tabs or claiming "done".

LOCATE_ACTIONS = ("click", "hover", "select", "unsure")


class LocateDecision(BaseModel):
    action: Literal["click", "hover", "select", "unsure"]
    element: Optional[int] = Field(None, description="ref of the control; null when unsure")
    option: Optional[str] = Field(None, description="select: the visible text of the option to choose")
    reason: str = Field(description="one short sentence")


LOCATE_SYSTEM_PROMPT = """You help a browser automation agent on an income-tax e-filing portal. \
The agent's fixed script was about to use a control, but the portal changed and its selector no \
longer matches. Find that control among the numbered controls on screen.

You get the goal (what the control does), the visible page text (personal data replaced with \
placeholders like [PAN], [NAME] or [AMOUNT]) and the numbered controls.

Answer with ONE of:
- click N: control N is the one (button, link, tab, menu item, checkbox, radio).
- hover N: control N is a menu that opens on hover and leads to the goal.
- select N with option "<visible text>": the goal is choosing that option in dropdown N.
- unsure: no control on screen clearly does this. Say unsure rather than guess.

Never choose anything that logs out, e-verifies, submits or files a return, pays, deletes, or \
changes account details or passwords; the agent refuses those."""


def build_locate_prompt(goal, page_text, elements):
    listing = "\n".join(e.describe() for e in elements) or "(none)"
    return (f"Goal: {goal}\n\n<page_text>\n{page_text}\n</page_text>\n\n"
            f"<controls>\n{listing}\n</controls>")


def _as_decision(d):
    """A LocateDecision (or its dict) as a Decision, for the agent's shared move code."""
    data = d.model_dump() if isinstance(d, BaseModel) else d
    return Decision.model_validate(data)


def build_prompt(goal, page_text, elements, history=(), tabs=()):
    listing = "\n".join(e.describe() for e in elements) or "(none)"
    moves = "\n".join(f"{i}. {h}" for i, h in enumerate(history, 1)) or "(none yet)"
    tab_list = "\n".join(f"[{i}] {t}" for i, t in enumerate(tabs, 1)) or "(one tab)"
    return (f"Goal: {goal}\n\n<your_earlier_moves>\n{moves}\n</your_earlier_moves>\n\n"
            f"<open_tabs>\n{tab_list}\n</open_tabs>\n\n"
            f"<page_text>\n{page_text}\n</page_text>\n\n"
            f"<controls>\n{listing}\n</controls>")


class ClaudeNavigator:
    """Claude-backed navigator. Uses structured output so the reply is always a Decision."""

    def __init__(self, model="claude-opus-5-5", effort="medium", client=None):
        if client is None:
            import anthropic
            client = anthropic.Anthropic()
        self.client = client
        self.model = model
        self.effort = effort

    def decide(self, goal, page_text, elements, history=(), tabs=()):
        return self._ask(SYSTEM_PROMPT, Decision, build_prompt(goal, page_text, elements, history, tabs))

    def locate(self, goal, page_text, elements):
        return _as_decision(self._ask(LOCATE_SYSTEM_PROMPT, LocateDecision,
                                      build_locate_prompt(goal, page_text, elements)))

    def _ask(self, system, model_cls, prompt):
        import anthropic

        try:
            response = self.client.beta.messages.parse(
                model=self.model,
                max_tokens=2000,
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",  # if the model declines, the API retries on a fallback model
                output_config={"effort": self.effort},
                output_format=model_cls,
                system=system,
                messages=[{"role": "user", "content": prompt}],
            )
        except anthropic.APIConnectionError as e:
            raise NavigatorError(f"Could not reach the Claude API: {e}") from e
        except anthropic.AuthenticationError as e:
            raise NavigatorError("Claude API key missing or invalid (set ANTHROPIC_API_KEY).") from e
        except anthropic.APIStatusError as e:
            raise NavigatorError(f"Claude API error {e.status_code}: {e.message}") from e
        except TypeError as e:
            # The SDK raises TypeError before sending when no credentials are configured.
            if "authentication" in str(e).lower():
                raise NavigatorError("No Claude credentials: set ANTHROPIC_API_KEY to enable the LLM fallback.") from e
            raise

        if response.stop_reason in ("refusal", "max_tokens") or response.parsed_output is None:
            return model_cls(action="unsure", element=None, reason=f"model stopped: {response.stop_reason}")
        return response.parsed_output


class NavigatorError(Exception):
    pass


# ----------------------------------------------------------------- Claude Code CLI

DECISION_SCHEMA = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": list(ACTIONS)},
        "element": {"type": ["integer", "null"]},
        "option": {"type": ["string", "null"]},
        "reason": {"type": "string"},
    },
    "required": ["action", "element", "option", "reason"],
    "additionalProperties": False,
}

LOCATE_SCHEMA = {**DECISION_SCHEMA, "properties": {**DECISION_SCHEMA["properties"],
                                                   "action": {"type": "string", "enum": list(LOCATE_ACTIONS)}}}


class ClaudeCliNavigator:
    """Same job as ClaudeNavigator, but through the Claude Code CLI (`claude -p`).

    Uses the logged-in Claude Code account instead of an API key, which is handy for
    local development. All Claude Code tools are switched off (`--tools ""`), so the
    model can only answer; it cannot run anything on this machine.
    """

    def __init__(self, model=None, executable="claude", timeout=120, run=None):
        import subprocess

        self.model = model
        self.executable = executable
        self.timeout = timeout
        self._run = run or subprocess.run

    def decide(self, goal, page_text, elements, history=(), tabs=()):
        return self._ask(SYSTEM_PROMPT, DECISION_SCHEMA, build_prompt(goal, page_text, elements, history, tabs))

    def locate(self, goal, page_text, elements):
        d = self._ask(LOCATE_SYSTEM_PROMPT, LOCATE_SCHEMA, build_locate_prompt(goal, page_text, elements))
        return d if d.action in LOCATE_ACTIONS else Decision(action="unsure", reason=f"locate gave {d.action}")

    def _ask(self, system, schema, prompt):
        import json
        import subprocess
        import tempfile

        cmd = [self.executable, "-p", "--tools", "", "--no-session-persistence",
               "--output-format", "json", "--json-schema", json.dumps(schema),
               "--system-prompt", system]
        if self.model:
            cmd += ["--model", self.model]
        try:
            with tempfile.TemporaryDirectory() as empty_dir:  # no project files or CLAUDE.md in reach
                proc = self._run(cmd, input=prompt, capture_output=True,
                                 text=True, timeout=self.timeout, cwd=empty_dir)
        except FileNotFoundError as e:
            raise NavigatorError("Claude Code CLI not found (install it or use the API navigator).") from e
        except subprocess.TimeoutExpired as e:
            raise NavigatorError(f"Claude Code CLI took longer than {self.timeout}s.") from e
        if proc.returncode != 0:
            raise NavigatorError(f"Claude Code CLI failed: {(proc.stderr or proc.stdout).strip()[:300]}")
        try:
            out = json.loads(proc.stdout)
        except ValueError as e:
            raise NavigatorError("Claude Code CLI returned something that is not JSON.") from e
        if out.get("is_error") or not out.get("structured_output"):
            return Decision(action="unsure", element=None, reason=f"CLI gave no decision ({out.get('subtype')})")
        try:
            return Decision.model_validate(out["structured_output"])
        except ValueError:
            return Decision(action="unsure", element=None, reason="CLI decision did not match the schema")


class RelayNavigator:
    """Stand-in for the API: writes each request to a file and waits for an answer file.

    For local development when neither an API key nor a logged-in Claude Code CLI is available:
    someone (or another Claude session) watches the folder and answers.

      <dir>/<id>.request.json   {"id", "system", "prompt", "schema"}   written by the agent
      <dir>/<id>.response.json  {"action", "element", "option", "reason"}  written by the answerer

    Folder from TAX_FETCH_RELAY_DIR (default: <project>/.run/llm_relay); wait time from
    TAX_FETCH_RELAY_TIMEOUT seconds (default 600). No answer in time -> NavigatorError.
    """

    def __init__(self, directory=None, timeout=None, poll=0.5):
        import os
        from pathlib import Path

        from .config import BACKEND_DIR

        self.dir = Path(directory or os.environ.get("TAX_FETCH_RELAY_DIR") or BACKEND_DIR.parent / ".run" / "llm_relay")
        self.timeout = float(timeout or os.environ.get("TAX_FETCH_RELAY_TIMEOUT", "600"))
        self.poll = poll

    def decide(self, goal, page_text, elements, history=(), tabs=()):
        return self._ask(SYSTEM_PROMPT, DECISION_SCHEMA, build_prompt(goal, page_text, elements, history, tabs))

    def locate(self, goal, page_text, elements):
        d = self._ask(LOCATE_SYSTEM_PROMPT, LOCATE_SCHEMA, build_locate_prompt(goal, page_text, elements))
        return d if d.action in LOCATE_ACTIONS else Decision(action="unsure", reason=f"locate gave {d.action}")

    def _ask(self, system, schema, prompt):
        import json
        import os
        import time
        import uuid

        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        rid = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
        req, resp = self.dir / f"{rid}.request.json", self.dir / f"{rid}.response.json"
        tmp = self.dir / f".{rid}.tmp"
        tmp.write_text(json.dumps({"id": rid, "system": system, "schema": schema,
                                   "prompt": prompt}, indent=2))
        os.replace(tmp, req)
        deadline = time.monotonic() + self.timeout
        try:
            while time.monotonic() < deadline:
                if resp.exists():
                    try:
                        data = json.loads(resp.read_text())
                    except ValueError:
                        time.sleep(self.poll)  # may be half-written
                        try:
                            data = json.loads(resp.read_text())
                        except ValueError:
                            return Decision(action="unsure", element=None, reason="relay answer is not JSON")
                    try:
                        return Decision.model_validate(data)
                    except ValueError:
                        return Decision(action="unsure", element=None, reason="relay answer did not match the schema")
                time.sleep(self.poll)
            raise NavigatorError(f"No relay answer within {self.timeout:.0f}s ({req.name}).")
        finally:
            for p in (req, resp):
                p.unlink(missing_ok=True)


# ------------------------------------------------------------------------ Groq

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_DEFAULT_MODEL = "openai/gpt-oss-120b"   # the strongest model on Groq for this (Dec 2026)


class GroqNavigator:
    """Same job as ClaudeNavigator, through Groq's OpenAI-compatible API (GROQ_API_KEY).

    Strict JSON-schema output, so the reply is always a Decision. Only the redacted page text
    and the numbered controls are sent, as with Claude. Standard library only (urllib)."""

    def __init__(self, model=None, effort="medium", api_key=None, timeout=60, opener=None):
        import os

        self.model = model or os.environ.get("TAX_FETCH_GROQ_MODEL") or GROQ_DEFAULT_MODEL
        self.effort = effort if effort in ("low", "medium", "high") else "medium"
        self.api_key = os.environ.get("GROQ_API_KEY", "") if api_key is None else api_key
        self.timeout = timeout
        if opener is None:
            import urllib.request
            opener = urllib.request.urlopen
        self._open = opener

    def decide(self, goal, page_text, elements, history=(), tabs=()):
        return self._ask(SYSTEM_PROMPT, Decision, DECISION_SCHEMA,
                         build_prompt(goal, page_text, elements, history, tabs))

    def locate(self, goal, page_text, elements):
        return _as_decision(self._ask(LOCATE_SYSTEM_PROMPT, LocateDecision, LOCATE_SCHEMA,
                                      build_locate_prompt(goal, page_text, elements)))

    def _ask(self, system, model_cls, schema, prompt):
        import json
        import urllib.error
        import urllib.request

        if not self.api_key:
            raise NavigatorError("No Groq credentials: set GROQ_API_KEY to enable the LLM fallback.")
        body = {"model": self.model, "temperature": 0, "max_completion_tokens": 2000,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
                "response_format": {"type": "json_schema",
                                    "json_schema": {"name": "decision", "strict": True, "schema": schema}}}
        if self.model.startswith("openai/gpt-oss"):
            body["reasoning_effort"] = self.effort
        req = urllib.request.Request(GROQ_URL, data=json.dumps(body).encode(), method="POST", headers={
            "Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json",
            "User-Agent": "itr-agent/1.0"})
        try:
            with self._open(req, timeout=self.timeout) as resp:
                data = json.load(resp)
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")[:300]
            if e.code == 401:
                raise NavigatorError("Groq API key missing or invalid (set GROQ_API_KEY).") from e
            raise NavigatorError(f"Groq API error {e.code}: {detail}") from e
        except (urllib.error.URLError, TimeoutError) as e:
            raise NavigatorError(f"Could not reach the Groq API: {e}") from e

        choice = (data.get("choices") or [{}])[0]
        content = (choice.get("message") or {}).get("content")
        if choice.get("finish_reason") != "stop" or not content:
            return model_cls(action="unsure", element=None, reason=f"model stopped: {choice.get('finish_reason')}")
        try:
            return model_cls.model_validate_json(content)
        except ValueError:
            return model_cls(action="unsure", element=None, reason="model reply was not a valid decision")


def make_navigator(kind="auto", model=None, effort="medium"):
    """kind: groq | api | cli | relay | auto (Groq if GROQ_API_KEY is set, else the Claude API if
    ANTHROPIC_API_KEY is set, else the Claude Code CLI if installed) | none."""
    import os
    import shutil

    if kind == "none":
        return None
    if kind == "relay":
        return RelayNavigator()
    if kind == "groq" or (kind == "auto" and os.environ.get("GROQ_API_KEY")):
        return GroqNavigator(model=model if model and not model.startswith("claude") else None, effort=effort)
    if kind == "auto":
        if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
            kind = "api"
        elif shutil.which("claude"):
            kind = "cli"
        else:
            kind = "api"  # will stop with a clear "no credentials" message
    if kind == "cli":
        return ClaudeCliNavigator(model=model)
    return ClaudeNavigator(model=model or "claude-opus-5-5", effort=effort)


# ----------------------------------------------------- CAPTCHA OCR (Claude Code CLI)

CAPTCHA_SYSTEM_PROMPT = (
    "You transcribe the characters shown in a CAPTCHA image for a browser automation agent "
    "that logs into an income-tax portal on behalf of its own account holder, who has asked "
    "for this. The image holds a short run of distorted letters and digits over a noisy "
    "background. Report exactly the characters you see, left to right."
)

CAPTCHA_READ_SCHEMA = {
    "type": "object",
    "properties": {
        "text": {"type": "string", "description": "the characters in the image, in order, no spaces"},
        "confident": {"type": "boolean", "description": "false if the image is unreadable or you are guessing"},
    },
    "required": ["text", "confident"],
    "additionalProperties": False,
}


class CaptchaUnavailable(Exception):
    """The CLI CAPTCHA reader could not run (not installed, timed out, or errored out).

    Distinct from reading the image and not making it out: that returns an empty string."""


class ClaudeCliCaptchaReader:
    """Reads a CAPTCHA image with the Claude Code CLI (`claude -p`).

    Uses the logged-in Claude Code account instead of an API key, like ClaudeCliNavigator.
    The PNG is written to a scratch dir and attached to the prompt with an `@path` mention;
    all tools are off (`--tools ""`), so the model can only transcribe — it cannot run
    anything on this machine or reach the image any other way. Returns the characters as an
    uppercase string, or "" when the model says it cannot read them; raises CaptchaUnavailable
    if the CLI itself could not be run (so the caller can fall back to a person)."""

    def __init__(self, model=None, executable="claude", timeout=60, run=None):
        import subprocess

        self.model = model
        self.executable = executable
        self.timeout = timeout
        self._run = run or subprocess.run

    def read(self, image):
        """image: PNG bytes. Returns the transcription (possibly "") or raises CaptchaUnavailable."""
        import json
        import os
        import subprocess
        import tempfile

        with tempfile.TemporaryDirectory() as work:   # scratch dir doubles as an empty cwd
            img_path = os.path.join(work, "captcha.png")
            with open(img_path, "wb") as fh:
                fh.write(image)
            prompt = (f"Transcribe the CAPTCHA in this image: @{img_path}\n"
                      "Return the characters exactly, in order, with no spaces. "
                      "If the image is unreadable, set confident to false.")
            cmd = [self.executable, "-p", "--tools", "", "--no-session-persistence",
                   "--output-format", "json", "--json-schema", json.dumps(CAPTCHA_READ_SCHEMA),
                   "--system-prompt", CAPTCHA_SYSTEM_PROMPT]
            if self.model:
                cmd += ["--model", self.model]
            try:
                proc = self._run(cmd, input=prompt, capture_output=True, text=True,
                                 timeout=self.timeout, cwd=work)
            except FileNotFoundError as e:
                raise CaptchaUnavailable("Claude Code CLI not found.") from e
            except subprocess.TimeoutExpired as e:
                raise CaptchaUnavailable(f"Claude Code CLI took longer than {self.timeout}s.") from e
        if proc.returncode != 0:
            raise CaptchaUnavailable(f"Claude Code CLI failed: {(proc.stderr or proc.stdout).strip()[:300]}")
        try:
            out = json.loads(proc.stdout)
        except ValueError as e:
            raise CaptchaUnavailable("Claude Code CLI returned something that is not JSON.") from e
        if out.get("is_error") or not out.get("structured_output"):
            raise CaptchaUnavailable(f"Claude Code CLI gave no reading ({out.get('subtype')}).")
        data = out["structured_output"]
        if not data.get("confident", True):
            return ""
        return "".join((data.get("text") or "").split()).upper()


def make_captcha_reader(kind="auto", model=None):
    """kind: cli (Claude Code CLI) | auto (the CLI if `claude` is installed, else None) | none."""
    import shutil

    if kind in ("none", None):
        return None
    if kind == "auto":
        kind = "cli" if shutil.which("claude") else "none"
    if kind == "none":
        return None
    return ClaudeCliCaptchaReader(model=model)
