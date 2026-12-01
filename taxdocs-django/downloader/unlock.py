"""
Open password-protected downloads.

The IT department locks files with the DOB (DDMMYYYY), sometimes prefixed
with the PAN. We try every likely combination. Uses pikepdf (bundled qpdf)
for PDFs and pyzipper for ZIPs (handles both ZipCrypto and AES).
"""
import json
import os
from pathlib import Path

import pikepdf
import pyzipper


def password_candidates(pan: str, dobs) -> list[str]:
    PAN, pan_l = (pan or '').upper(), (pan or '').lower()
    out = []
    for dob in dobs:
        if not dob:
            continue
        for c in (dob, PAN + dob, pan_l + dob, dob + PAN, dob + pan_l):
            if c not in out:
                out.append(c)
    for c in (PAN, pan_l):
        if c and c not in out:
            out.append(c)
    return out


def unlock_pdf(path: Path, candidates, log) -> bool:
    """Decrypt in place. Returns True if the file ends up unlocked."""
    try:
        with pikepdf.open(path):
            pass
        log(f'  {path.name} is not password-protected')
        return True
    except pikepdf.PasswordError:
        pass
    except Exception as e:
        log(f'  could not read {path.name} as PDF: {e}')
        return False

    for pwd in candidates:
        try:
            pdf = pikepdf.open(path, password=pwd)
        except pikepdf.PasswordError:
            continue
        tmp = path.with_suffix('.unlocked.tmp')
        with pdf:
            pdf.save(tmp)
        os.replace(tmp, path)
        log(f'  unlocked {path.name}')
        return True

    log(f'  {path.name} is still locked: none of {len(candidates)} password guesses worked'
        + ('' if candidates else ' (no date of birth known)'))
    return False


def _zip_needs_password(zf) -> bool:
    return any(info.flag_bits & 0x1 for info in zf.infolist())


def extract_zip(path: Path, out_dir: Path, candidates, log):
    """Extract a (possibly locked) ZIP into out_dir. Returns extracted paths or None."""
    try:
        zf = pyzipper.AESZipFile(path)
    except Exception as e:
        log(f'  {path.name} is not a readable ZIP: {e}')
        return None

    with zf:
        members = [i for i in zf.infolist() if not i.is_dir()]
        pwd_ok = None
        if _zip_needs_password(zf):
            for pwd in candidates:
                try:
                    zf.setpassword(pwd.encode())
                    zf.read(members[0])
                    pwd_ok = pwd
                    break
                except (RuntimeError, pyzipper.BadZipFile, Exception):
                    continue
            if pwd_ok is None:
                log(f'  {path.name} is locked and none of {len(candidates)} password guesses worked'
                    + ('' if candidates else ' (no date of birth known)'))
                return None

        extracted = []
        for info in members:
            # Never trust paths inside an archive: keep only the file name.
            name = Path(info.filename).name
            if not name:
                continue
            target = out_dir / name
            target.write_bytes(zf.read(info))
            extracted.append(target)
        log(f'  extracted {", ".join(p.name for p in extracted)} from {path.name}'
            + (' (unlocked)' if pwd_ok else ''))
        return extracted


def describe_json(path: Path, log):
    """Check a downloaded JSON file is readable and say what is in it."""
    raw = path.read_bytes()
    try:
        data = json.loads(raw.decode('utf-8-sig'))
    except (UnicodeDecodeError, ValueError):
        log(f'  {path.name}: this is the portal\'s encrypted JSON. It opens only in the '
            f'AIS Utility from the AIS portal, not as plain JSON')
        return False
    if isinstance(data, dict):
        keys = list(data.keys())
        more = '…' if len(keys) > 8 else ''
        log(f'  {path.name}: valid JSON, top-level fields: {", ".join(map(str, keys[:8]))}{more}')
    else:
        log(f'  {path.name}: valid JSON ({type(data).__name__} of {len(data)} items)')
    return True
