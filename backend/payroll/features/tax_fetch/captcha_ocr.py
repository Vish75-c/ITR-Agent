"""Free, local CAPTCHA reading: image pre-processing + Tesseract OCR (TAX_FETCH_CAPTCHA_MODE=ocr).

No API key and no network: the `tesseract` binary runs on this machine
(macOS: `brew install tesseract`; Debian / the Docker image: `apt-get install tesseract-ocr`).
Only Pillow is needed on the Python side.

A CAPTCHA is drawn to defeat plain OCR (noise, strike-through lines, tilted characters), so
the picture is cleaned up before Tesseract sees it:

  1. normalise: flatten transparency, grayscale, resize to a fixed height, auto-contrast,
     invert if the text is light on dark
  2. binarise with an Otsu threshold (dark pixels = ink)
  3. find long straight strike-through lines (the straight line that covers the most ink
     from the left edge to the right) and erase them, except where they cross a character:
     a pixel on the line is wiped only when the ink run through it is line-thin
  4. split the ink into characters (connected components, merged/split to the expected count)
  5. read each character alone (--psm 10, CAPTCHA alphabet only) at several rotations,
     keeping the most confident reading, since each character is tilted differently

If splitting finds nothing usable, the whole cleaned line is read instead (--psm 7). The
reader returns its best reading even when it may be wrong: a rejected answer makes the
portal show a fresh image, which is the cheapest way to get a better one. It returns "" only
when it can read nothing at all.

On the bundled mock portal's CAPTCHA (200 samples) this reads ~78% of characters and ~1 in 3
whole CAPTCHAs right first time, ~2 s each; a rejected answer brings a fresh image, so
TAX_FETCH_CAPTCHA_OCR_TRIES attempts (default 5) get most CAPTCHAs through.
"""

import io
import shutil
import subprocess
from collections import Counter

from PIL import Image, ImageOps

from .navigator import CaptchaUnavailable

DEFAULT_CHARSET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
NORMAL_HEIGHT = 70            # every image is resized to this height before cleaning
LINE_MIN_COVERAGE = 0.55      # share of a candidate line's points that must be ink
LINE_THICKNESS = 3            # ink runs this thin (px, at NORMAL_HEIGHT) on a line are the line
MIN_GLYPH_PIXELS = 60         # smaller blobs are noise
ROTATIONS = (-24, -16, -8, 0, 8, 16, 24)

# Tesseract confusions, used only when the character it read is not in the alphabet.
_LOOKALIKES = {"0": "O", "O": "0", "1": "I", "I": "1", "5": "S", "S": "5", "8": "B", "B": "8",
               "2": "Z", "Z": "2", "6": "G", "G": "6", "|": "I", "$": "S", "€": "E", "@": "Q"}


# ------------------------------------------------------------------ 1-2: normalise, binarise

def otsu_threshold(hist):
    """Otsu threshold (0-255) for a 256-bin histogram."""
    total = sum(hist)
    sum_all = sum(i * h for i, h in enumerate(hist))
    sum_b = w_b = 0
    best, best_t = -1.0, 127
    for t in range(256):
        w_b += hist[t]
        if not w_b:
            continue
        w_f = total - w_b
        if not w_f:
            break
        sum_b += t * hist[t]
        m_b, m_f = sum_b / w_b, (sum_all - sum_b) / w_f
        between = w_b * w_f * (m_b - m_f) ** 2
        if between > best:
            best, best_t = between, t
    return best_t


def normalise(image_bytes):
    """PNG/JPEG bytes -> grayscale 'L' image, NORMAL_HEIGHT tall, dark text on light."""
    src = Image.open(io.BytesIO(image_bytes))
    src.load()
    if src.mode in ("RGBA", "LA", "P"):
        src = src.convert("RGBA")
        src = Image.alpha_composite(Image.new("RGBA", src.size, (255, 255, 255, 255)), src)
    gray = ImageOps.grayscale(src.convert("RGB"))
    w, h = gray.size
    if h != NORMAL_HEIGHT:
        gray = gray.resize((max(1, round(w * NORMAL_HEIGHT / h)), NORMAL_HEIGHT), Image.LANCZOS)
    hist = gray.histogram()
    if sum(hist[:128]) > sum(hist[128:]):          # light text on a dark background
        gray = ImageOps.invert(gray)
    return ImageOps.autocontrast(gray, cutoff=1)


class Mask:
    """A binary ink mask: rows of bytearrays, 1 = ink."""

    def __init__(self, w, h, rows=None):
        self.w, self.h = w, h
        self.rows = rows or [bytearray(w) for _ in range(h)]

    @classmethod
    def from_gray(cls, gray):
        t = otsu_threshold(gray.histogram())
        w, h = gray.size
        data = gray.tobytes()
        return cls(w, h, [bytearray(1 if p <= t else 0 for p in data[y * w:(y + 1) * w]) for y in range(h)])

    def copy(self):
        return Mask(self.w, self.h, [bytearray(r) for r in self.rows])

    def ink(self, x, y):
        return 0 <= x < self.w and 0 <= y < self.h and self.rows[y][x]


# ------------------------------------------------------------------ 3: strike-through lines

def find_lines(mask, min_coverage=LINE_MIN_COVERAGE, max_lines=6):
    """Straight edge-to-edge lines (y at the left edge, y at the right edge) that are mostly ink."""
    w, h = mask.w, mask.h
    if w < 10 or h < 10:
        return []
    xs = range(0, w, 2)
    rows = mask.rows
    scored = []
    for y1 in range(h):
        for y2 in range(h):
            slope = (y2 - y1) / (w - 1)
            hit = 0
            for x in xs:
                y = int(y1 + slope * x + 0.5)
                if rows[y][x] or (y and rows[y - 1][x]) or (y < h - 1 and rows[y + 1][x]):
                    hit += 1
            scored.append((hit / len(xs), y1, y2))
    scored.sort(reverse=True)
    found = []
    for cov, y1, y2 in scored:
        if cov < min_coverage or len(found) >= max_lines:
            break
        if any(abs(y1 - a) <= 3 and abs(y2 - b) <= 3 for _, a, b in found):
            continue                               # same line, slightly shifted
        found.append((cov, y1, y2))
    return found


def remove_lines(mask, lines, thickness=LINE_THICKNESS):
    """Erase each line where its ink run is line-thin; keep it where it crosses a character."""
    out = mask.copy()
    rows, w, h = out.rows, out.w, out.h
    for _, y1, y2 in lines:
        slope = (y2 - y1) / (w - 1)
        for x in range(w):
            yc = int(y1 + slope * x + 0.5)
            y = next((yy for yy in (yc, yc - 1, yc + 1) if 0 <= yy < h and rows[yy][x]), None)
            if y is None:
                continue
            top = bot = y
            while top > 0 and rows[top - 1][x]:
                top -= 1
            while bot < h - 1 and rows[bot + 1][x]:
                bot += 1
            if bot - top + 1 <= thickness:
                for yy in range(top, bot + 1):
                    rows[yy][x] = 0
    return out


# ------------------------------------------------------------------ 4: characters

def _components(mask):
    """8-connected ink blobs, as lists of (x, y)."""
    seen = [bytearray(mask.w) for _ in range(mask.h)]
    rows, w, h = mask.rows, mask.w, mask.h
    comps = []
    for y0 in range(h):
        for x0 in range(w):
            if not rows[y0][x0] or seen[y0][x0]:
                continue
            seen[y0][x0] = 1
            stack, pts = [(x0, y0)], []
            while stack:
                x, y = stack.pop()
                pts.append((x, y))
                for dy in (-1, 0, 1):
                    ny = y + dy
                    if not 0 <= ny < h:
                        continue
                    for dx in (-1, 0, 1):
                        nx = x + dx
                        if 0 <= nx < w and rows[ny][nx] and not seen[ny][nx]:
                            seen[ny][nx] = 1
                            stack.append((nx, ny))
            comps.append(pts)
    return comps


def split_characters(mask, count=None):
    """Ink -> one 'L' image per character, left to right. With `count`, blobs are split
    (widest first, at the thinnest column) or merged (smallest first) until there are that many."""
    groups = []                                    # [x0, x1, points]
    for pts in sorted((c for c in _components(mask) if len(c) >= 25), key=lambda c: min(p[0] for p in c)):
        xs = [p[0] for p in pts]
        x0, x1 = min(xs), max(xs)
        last = groups[-1] if groups else None
        if last and min(x1, last[1]) - x0 > 0.5 * (x1 - x0 + 1):   # mostly inside the previous one
            last[1] = max(last[1], x1)
            last[2] = last[2] + pts
        else:
            groups.append([x0, x1, pts])
    groups = [g for g in groups if len(g[2]) >= MIN_GLYPH_PIXELS] or groups
    if count:
        while groups and len(groups) < count:
            i = max(range(len(groups)), key=lambda k: groups[k][1] - groups[k][0])
            x0, x1, pts = groups[i]
            if x1 - x0 < 4:
                break
            cols = Counter(p[0] for p in pts)
            span = x1 - x0
            cut = min(range(x0 + span // 3, x1 - span // 3 + 1) or [x0 + span // 2], key=lambda c: cols.get(c, 0))
            groups[i:i + 1] = [[x0, cut - 1, [p for p in pts if p[0] < cut]],
                               [cut, x1, [p for p in pts if p[0] >= cut]]]
        while len(groups) > count:
            i = min(range(len(groups)), key=lambda k: len(groups[k][2]))
            if i == len(groups) - 1:
                j = i - 1
            elif i == 0:
                j = 1
            else:
                j = i - 1 if groups[i][0] - groups[i - 1][1] <= groups[i + 1][0] - groups[i][1] else i + 1
            a, b = sorted((i, j))
            groups[a:b + 1] = [[groups[a][0], groups[b][1], groups[a][2] + groups[b][2]]]
    glyphs = []
    for _, _, pts in groups:
        if not pts:
            continue
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        x0, y0 = min(xs), min(ys)
        img = Image.new("L", (max(xs) - x0 + 1, max(ys) - y0 + 1), 255)
        px = img.load()
        for x, y in pts:
            px[x - x0, y - y0] = 0
        glyphs.append(img)
    return glyphs


def mask_image(mask):
    img = Image.new("L", (mask.w, mask.h), 255)
    img.putdata([0 if v else 255 for row in mask.rows for v in row])
    return img


def clean(image_bytes):
    """The cleaned-up ink mask (lines removed) of a CAPTCHA image."""
    mask = Mask.from_gray(normalise(image_bytes))
    return remove_lines(mask, find_lines(mask))


# ------------------------------------------------------------------ 5: reading

def clean_text(raw, charset=DEFAULT_CHARSET, uppercase=True):
    """Tesseract output -> only allowed characters, lookalikes mapped in."""
    out = []
    for ch in raw:
        if ch.isspace():
            continue
        c = ch.upper() if uppercase else ch
        if c in charset:
            out.append(c)
        elif _LOOKALIKES.get(c) and _LOOKALIKES[c] in charset:
            out.append(_LOOKALIKES[c])
    return "".join(out)


class TesseractCaptchaReader:
    """Reads a CAPTCHA image locally with Tesseract. Same interface as ClaudeCliCaptchaReader:
    read(png_bytes) -> the characters (uppercase), "" when nothing could be read, or
    CaptchaUnavailable when the tesseract binary cannot run."""

    name = "Tesseract OCR"

    def __init__(self, charset=DEFAULT_CHARSET, length=None, executable="tesseract", timeout=20,
                 run=None, uppercase=True, rotations=ROTATIONS):
        self.charset = charset
        self.length = length or None
        self.executable = executable
        self.timeout = timeout
        self.uppercase = uppercase
        self.rotations = rotations
        self._run = run or subprocess.run

    @staticmethod
    def available(executable="tesseract"):
        return shutil.which(executable) is not None

    def _tesseract(self, img, psm):
        """Run tesseract on one image; returns [(text, confidence)] per word it found."""
        buf = io.BytesIO()
        img.save(buf, "PNG")
        whitelist = self.charset + (self.charset.lower() if self.uppercase else "")
        cmd = [self.executable, "stdin", "stdout", "--oem", "1", "--psm", str(psm),
               "-c", f"tessedit_char_whitelist={whitelist}",
               "-c", "load_system_dawg=0", "-c", "load_freq_dawg=0", "tsv"]
        try:
            proc = self._run(cmd, input=buf.getvalue(), capture_output=True, timeout=self.timeout)
        except FileNotFoundError as e:
            raise CaptchaUnavailable("tesseract is not installed (macOS: brew install tesseract).") from e
        except subprocess.TimeoutExpired as e:
            raise CaptchaUnavailable(f"tesseract took longer than {self.timeout}s.") from e
        out, err = proc.stdout, proc.stderr
        out = out.decode(errors="replace") if isinstance(out, bytes) else (out or "")
        if proc.returncode != 0:
            err = err.decode(errors="replace") if isinstance(err, bytes) else (err or "")
            raise CaptchaUnavailable(f"tesseract failed: {err.strip()[:300]}")
        words = []
        for line in out.splitlines()[1:]:
            f = line.split("\t")
            if len(f) >= 12 and f[11].strip():
                try:
                    conf = float(f[10])
                except ValueError:
                    conf = 0.0
                words.append((clean_text(f[11], self.charset, self.uppercase), conf))
        return words

    def read_character(self, glyph):
        """(character, confidence) for one character image, trying each rotation."""
        big = glyph.resize((glyph.size[0] * 3, glyph.size[1] * 3), Image.LANCZOS)
        best = ("", -1.0)
        for angle in self.rotations:
            img = big.rotate(angle, resample=Image.BICUBIC, expand=True, fillcolor=255)
            img = ImageOps.expand(img.point(lambda p: 0 if p < 128 else 255), border=30, fill=255)
            for text, conf in self._tesseract(img, 10):
                if len(text) == 1 and conf > best[1]:
                    best = (text, conf)
        return best

    def read_line(self, mask):
        """Whole cleaned image as one line of text (fallback when splitting fails)."""
        img = mask_image(mask)
        img = ImageOps.expand(img.resize((img.size[0] * 3, img.size[1] * 3), Image.LANCZOS)
                              .point(lambda p: 0 if p < 128 else 255), border=36, fill=255)
        return "".join(t for t, _ in self._tesseract(img, 7))

    def read_detail(self, image):
        """(answer, [(char, confidence), ...]); confidence -1 when read as a whole line."""
        try:
            mask = clean(image)
        except Exception as e:                     # not an image Pillow can open
            raise CaptchaUnavailable(f"could not open the CAPTCHA image ({e}).") from e
        glyphs = split_characters(mask, self.length)
        if glyphs:
            chars = [self.read_character(g) for g in glyphs]
            if all(c for c, _ in chars):
                return "".join(c for c, _ in chars), chars
        text = self.read_line(mask)
        return text, [(c, -1.0) for c in text]

    def read(self, image):
        return self.read_detail(image)[0]


def make_tesseract_reader(charset=None, length=None):
    """A TesseractCaptchaReader, or None if the tesseract binary is not installed."""
    if not TesseractCaptchaReader.available():
        return None
    return TesseractCaptchaReader(charset=charset or DEFAULT_CHARSET, length=length or None)
