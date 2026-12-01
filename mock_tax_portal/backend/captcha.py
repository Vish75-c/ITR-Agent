"""CAPTCHA for TaxDesk (mock).

Modes (CAPTCHA_MODE in .env):
  test  - the image shows a random answer, but the fixed test answer (TEST01) is
          also accepted, like the test keys real CAPTCHA services give site owners.
  human - only the random answer shown in the image is accepted.
  off   - no CAPTCHA at all.

Answers are kept in server memory, never in the (readable) session cookie.
Each challenge belongs to one logged-in PAN, expires after a short time and can
be checked only once: a wrong answer means a new challenge.
"""

import hmac
import io
import random
import secrets
import threading
import time

from PIL import Image, ImageDraw, ImageFilter, ImageFont

ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I lookalikes
LENGTH = 6
TTL_SECONDS = 120
MAX_PENDING_PER_OWNER = 5
VALID_MODES = ("test", "human", "off")


class CaptchaStore:
    def __init__(self):
        self._items = {}
        self._lock = threading.Lock()

    def _prune(self, now):
        for cid in [c for c, e in self._items.items() if e["expires"] <= now]:
            del self._items[cid]

    def new(self, owner, purpose):
        """Create a challenge for `owner` (a PAN) and `purpose` (e.g. "ais:2025-26:json")."""
        now = time.time()
        with self._lock:
            self._prune(now)
            mine = sorted((e["expires"], c) for c, e in self._items.items() if e["owner"] == owner)
            for _, cid in mine[: max(0, len(mine) - MAX_PENDING_PER_OWNER + 1)]:
                del self._items[cid]
            cid = secrets.token_urlsafe(12)
            self._items[cid] = {
                "owner": owner,
                "purpose": purpose,
                "answer": "".join(secrets.choice(ALPHABET) for _ in range(LENGTH)),
                "expires": now + TTL_SECONDS,
            }
            return cid

    def answer(self, cid, owner):
        with self._lock:
            e = self._items.get(cid)
            if not e or e["owner"] != owner or e["expires"] <= time.time():
                return None
            return e["answer"]

    def verify(self, cid, owner, given, purpose, mode, test_answer):
        """Check and consume a challenge. Returns (ok, error_code)."""
        with self._lock:
            e = self._items.pop(cid, None) if cid else None  # single use, right or wrong
        if e is None or e["owner"] != owner:
            return False, "captcha_missing"
        if e["expires"] <= time.time():
            return False, "captcha_expired"
        if e["purpose"] != purpose:
            return False, "captcha_wrong_purpose"
        given = (given or "").strip().upper()
        if hmac.compare_digest(given, e["answer"]):
            return True, None
        if mode == "test" and hmac.compare_digest(given, test_answer.upper()):
            return True, None
        return False, "captcha_wrong"


def render_png(text, seed=None):
    """Draw `text` as a noisy, slightly distorted PNG and return the bytes."""
    rng = random.Random(seed)
    width, height = 220, 70
    img = Image.new("RGB", (width, height), (238, 242, 245))
    draw = ImageDraw.Draw(img)

    for _ in range(6):  # background noise lines
        draw.line([(rng.randint(0, width), rng.randint(0, height)) for _ in range(2)],
                  fill=(rng.randint(150, 200),) * 3, width=1)

    font = ImageFont.load_default(size=38)
    x = 14
    for ch in text:
        glyph = Image.new("RGBA", (48, 60), (0, 0, 0, 0))
        ImageDraw.Draw(glyph).text((8, 4), ch, font=font,
                                   fill=(rng.randint(10, 70), rng.randint(40, 90), rng.randint(60, 110)))
        glyph = glyph.rotate(rng.uniform(-25, 25), resample=Image.BICUBIC, expand=False)
        img.paste(glyph, (x, rng.randint(0, 10)), glyph)
        x += rng.randint(29, 33)

    for _ in range(3):  # strike-through lines
        y1, y2 = rng.randint(15, height - 15), rng.randint(15, height - 15)
        draw.line([(0, y1), (width, y2)], fill=(rng.randint(60, 120),) * 3, width=2)
    for _ in range(250):  # speckles
        draw.point((rng.randint(0, width - 1), rng.randint(0, height - 1)), fill=(rng.randint(80, 180),) * 3)

    img = img.filter(ImageFilter.SMOOTH)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()
