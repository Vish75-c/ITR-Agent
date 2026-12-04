"""Reads one CAPTCHA with ddddocr: PNG bytes on stdin, the characters on stdout.

Run by captcha_dddd.DdddocrCaptchaReader in its own process, so ddddocr (onnxruntime) can live
in a separate Python where it installs (3.12; the backend may be newer). No Django, no network.

The live AIS CAPTCHA is black text crossed by coloured lines on a cream background, so only
near-black pixels are kept before ddddocr reads it: that removes the lines outright. On the two
live AIS samples this read both right at every cutoff from 80 to 160 (raw image: one of two).
"""

import contextlib
import io
import os
import re
import sys

BLACK_CUTOFF = int(os.environ.get("TAX_FETCH_DDDDOCR_BLACK_CUTOFF", "120"))


def black_only(png, cutoff=BLACK_CUTOFF):
    from PIL import Image

    im = Image.open(io.BytesIO(png)).convert("RGB")
    out = Image.new("L", im.size, 255)
    src, dst = im.load(), out.load()
    for y in range(im.size[1]):
        for x in range(im.size[0]):
            if max(src[x, y]) < cutoff:
                dst[x, y] = 0
    buf = io.BytesIO()
    out.save(buf, "PNG")
    return buf.getvalue()


def main():
    png = sys.stdin.buffer.read()
    with contextlib.redirect_stdout(sys.stderr):         # ddddocr may print banners
        import ddddocr

        ocr = ddddocr.DdddOcr(show_ad=False)
        text = ocr.classification(black_only(png))
    sys.stdout.write(re.sub(r"[^A-Z0-9]", "", text.upper()))


if __name__ == "__main__":
    main()
