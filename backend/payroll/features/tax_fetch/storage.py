"""Where fetched files go, and how they are written.

    media/tax_fetch/<PAN>/FY<year>/AIS_<timestamp>.json
    media/tax_fetch/<PAN>/AY<year>/ITR_<form>_<ack-no>.pdf      (Download Form)
    media/tax_fetch/<PAN>/AY<year>/ITR-V_<ack-no>.pdf           (Download Receipt)
    media/tax_fetch/<PAN>/AY<year>/ITR_<form>_<ack-no>.json     (Download JSON)

Unchanged files are not stored twice: if a download has the same SHA-256 as a version
already saved, nothing new is written. A changed file is saved as a new version
(..._v2, _v3, ...) and the old ones are kept.

The media folder is private: git-ignored, never served publicly, folders 0700 and files 0600.
"""

import hashlib
import os
import shutil
from datetime import datetime
from pathlib import Path


def sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def _private_dir(path, root):
    """Create `path` and make it and every folder between it and `root` owner-only (0700)."""
    path, root = Path(path).resolve(), Path(root).resolve()
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(root, 0o700)
    for p in [path, *path.parents]:
        if p == root or root not in p.parents:
            break
        os.chmod(p, 0o700)
    return path


def ais_path(media_dir, pan, fy, when=None, ext="json"):
    """media/<PAN>/FY<fy>/AIS_<time>.json (or .pdf: the printable AIS, next to the JSON)."""
    when = when or datetime.now()
    folder = Path(media_dir) / pan / f"FY{fy}"
    return folder / f"AIS_{when:%Y%m%dT%H%M%S}.{ext}"


def store(tmp_file, final_path, media_dir):
    """Move a checked download into place with private permissions; return its path."""
    final_path = Path(final_path)
    _private_dir(final_path.parent, media_dir)
    shutil.move(str(tmp_file), final_path)
    os.chmod(final_path, 0o600)
    return final_path


def reject(tmp_file, media_dir, label):
    """Keep a file that failed its checks out of the taxpayer folders, for debugging."""
    folder = _private_dir(Path(media_dir) / "_rejected", media_dir)
    target = folder / f"{datetime.now():%Y%m%dT%H%M%S}-{label}"
    shutil.move(str(tmp_file), target)
    os.chmod(target, 0o600)
    return target


def return_path(media_dir, pan, ay, doc, itr_form, ack_no):
    folder = Path(media_dir) / pan / f"AY{ay}"
    names = {
        "form": f"ITR_{itr_form}_{ack_no}.pdf",
        "receipt": f"ITR-V_{ack_no}.pdf",
        "json": f"ITR_{itr_form}_{ack_no}.json",
        "form_json": f"ITR_{itr_form}_{ack_no}_from-json.pdf",   # built here from the JSON (itr_pdf.py)
    }
    return folder / names[doc]


def versions_of(final_path, family_glob=None):
    """Existing files that are versions of `final_path` (same folder, same name family)."""
    final_path = Path(final_path)
    if not final_path.parent.exists():
        return []
    pattern = family_glob or f"{final_path.stem}*{final_path.suffix}"
    return sorted(p for p in final_path.parent.glob(pattern) if p.is_file())


def store_versioned(tmp_file, final_path, media_dir, family_glob=None):
    """Store `tmp_file` at `final_path` unless an identical version exists.

    Returns (path, unchanged). When unchanged, `path` is the existing identical file and
    nothing is written. When the name is taken by different content, saves `<stem>_vN`.
    """
    final_path = Path(final_path)
    digest = sha256_of(tmp_file)
    existing = versions_of(final_path, family_glob)
    for old in existing:
        if sha256_of(old) == digest:
            Path(tmp_file).unlink()
            return old, True
    target = final_path
    n = 1
    while target.exists():
        n += 1
        target = final_path.with_name(f"{final_path.stem}_v{n}{final_path.suffix}")
    return store(tmp_file, target, media_dir), False


def looks_complete(path, doc):
    """True if a saved filed-return document can be reused: a real PDF (starts with %PDF,
    not e.g. a Java-serialised wrapper) or JSON that parses."""
    path = Path(path)
    try:
        if path.stat().st_size == 0:
            return False
        if doc == "json":
            import json
            with open(path, "rb") as f:
                json.load(f)
            return True
        with open(path, "rb") as f:
            return f.read(1024).lstrip().startswith(b"%PDF")
    except (OSError, ValueError):
        return False


JAVA_SERIAL_MAGIC = b"\xac\xed\x00\x05"


def unwrap_java_pdf(path):
    """The live portal sends some PDFs (ITR forms and ITR-Vs from about AY 2023-24 on) wrapped
    in a Java-serialised object: AC ED 00 05 ..., the real PDF in the middle. Rewrite `path`
    as the plain PDF (from %PDF to the last %%EOF). True if it was unwrapped; files that are
    not wrapped, or hold no complete PDF, are left as they are."""
    path = Path(path)
    with open(path, "rb") as f:
        data = f.read()
    if not data.startswith(JAVA_SERIAL_MAGIC):
        return False
    start, end = data.find(b"%PDF"), data.rfind(b"%%EOF")
    if start < 0 or end < start:
        return False
    tmp = path.with_name(path.name + ".unwrap")
    with open(tmp, "wb") as f:
        f.write(data[start:end + len(b"%%EOF")] + b"\n")
    os.chmod(tmp, os.stat(path).st_mode & 0o777)
    os.replace(tmp, path)
    return True
