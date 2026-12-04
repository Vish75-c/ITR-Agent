"""Local CAPTCHA reading with ddddocr (TAX_FETCH_CAPTCHA_MODE=ddddocr; the default on a live portal).

ddddocr is a free, open-source OCR model that runs on this machine: no API key, no network.
It needs onnxruntime, which does not install on Python 3.15, so it runs in a helper process
(captcha_dddd_helper.py) under a Python that has it:

  1. TAX_FETCH_DDDDOCR_PYTHON, if set
  2. this Python, if ddddocr imports here (the Docker image: Python 3.12)
  3. backend/.venv-captcha/bin/python (start.sh creates it with python3.12)

Only the CAPTCHA picture goes to the helper.
"""

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

from .navigator import CaptchaUnavailable

HELPER = Path(__file__).with_name("captcha_dddd_helper.py")
BACKEND = Path(__file__).resolve().parents[3]
LOCAL_VENV_PYTHON = BACKEND / ".venv-captcha" / "bin" / "python"


def find_python():
    """The Python that can run ddddocr, or None."""
    configured = os.environ.get("TAX_FETCH_DDDDOCR_PYTHON", "").strip()
    if configured:
        return configured if Path(configured).exists() else None
    if importlib.util.find_spec("ddddocr") is not None:
        return sys.executable
    return str(LOCAL_VENV_PYTHON) if LOCAL_VENV_PYTHON.exists() else None


class DdddocrCaptchaReader:
    name = "ddddocr"

    def __init__(self, python, timeout=30, run=None):
        self.python = python
        self.timeout = timeout
        self._run = run or subprocess.run

    def read(self, image):
        """image: PNG bytes. Returns the characters (A-Z, 0-9; possibly "") or raises
        CaptchaUnavailable when the helper could not run."""
        try:
            proc = self._run([self.python, "-I", str(HELPER)], input=image, capture_output=True,
                             timeout=self.timeout)
        except FileNotFoundError as e:
            raise CaptchaUnavailable(f"no Python at {self.python}") from e
        except subprocess.TimeoutExpired as e:
            raise CaptchaUnavailable(f"ddddocr took longer than {self.timeout}s") from e
        if proc.returncode != 0:
            err = (proc.stderr or b"").decode(errors="replace").strip().splitlines()
            raise CaptchaUnavailable("ddddocr failed: " + (err[-1] if err else f"exit {proc.returncode}"))
        return proc.stdout.decode(errors="replace").strip()


def make_ddddocr_reader():
    """A DdddocrCaptchaReader, or None if no Python with ddddocr is available."""
    python = find_python()
    return DdddocrCaptchaReader(python) if python else None
