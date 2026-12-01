"""
Background job runner.

Each download takes a minute or more and opens a Chrome window, so it runs in
one worker thread, one job at a time (the portal also dislikes parallel
logins). Pages poll the job's status and log.
"""
import asyncio
import queue
import re
import subprocess
import threading
import traceback
import zipfile
from datetime import datetime
from pathlib import Path

from django.conf import settings
from django.db import close_old_connections
from django.db.models import TextField, Value
from django.db.models.functions import Concat
from django.utils import timezone

from . import portal, unlock
from .models import Assessee, Job

_queue: 'queue.Queue[int]' = queue.Queue()
_lock = threading.Lock()
_thread = None
_started = False


def startup():
    """Run once per app start, before any job is created (called by views)."""
    global _started
    with _lock:
        if _started:
            return
        _started = True
    recover_stale_jobs()


def enqueue(job: Job):
    _ensure_worker()
    _queue.put(job.pk)


def recover_stale_jobs():
    """Jobs left 'running' or 'queued' by a previous run of the app can never
    finish; mark them failed rather than surprise the user by re-running."""
    Job.objects.filter(status__in=[Job.RUNNING, Job.QUEUED]).update(
        status=Job.FAILED, error='The app was closed before this job finished.',
        finished_at=timezone.now())


def _ensure_worker():
    global _thread
    with _lock:
        if _thread and _thread.is_alive():
            return
        _thread = threading.Thread(target=_loop, name='taxdocs-worker', daemon=True)
        _thread.start()


def _loop():
    while True:
        pk = _queue.get()
        try:
            claimed = Job.objects.filter(pk=pk, status=Job.QUEUED).update(
                status=Job.RUNNING, started_at=timezone.now())
            if claimed:
                run_job(pk)
        except Exception as e:
            JobLog(pk)('Internal error:\n' + traceback.format_exc())
            Job.objects.filter(pk=pk).update(status=Job.FAILED, error=str(e)[:500],
                                             finished_at=timezone.now())
        finally:
            close_old_connections()


def _append_log(pk, line):
    Job.objects.filter(pk=pk).update(log=Concat('log', Value(line), output_field=TextField()))


class _DbWriter:
    """Playwright's sync API runs an asyncio loop in the calling thread, and
    Django refuses database calls while a loop is running there. So while
    Playwright is active, log lines are written by this separate thread. Each
    call waits for its write, which keeps the log in order."""

    def __init__(self):
        self._q = queue.Queue()
        self._thread = None
        self._lock = threading.Lock()

    def run(self, fn, *args):
        with self._lock:
            if not (self._thread and self._thread.is_alive()):
                self._thread = threading.Thread(target=self._loop, name='taxdocs-db-writer', daemon=True)
                self._thread.start()
        done = threading.Event()
        box = {}
        self._q.put((fn, args, done, box))
        done.wait()
        if 'error' in box:
            raise box['error']

    def _loop(self):
        while True:
            fn, args, done, box = self._q.get()
            try:
                fn(*args)
            except Exception as e:
                box['error'] = e
            finally:
                close_old_connections()
                done.set()


_db_writer = _DbWriter()


def _in_event_loop() -> bool:
    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return False


class JobLog:
    """Append timestamped lines to Job.log without rewriting the row."""

    def __init__(self, pk):
        self.pk = pk

    def __call__(self, msg):
        line = f'[{datetime.now():%H:%M:%S}] {msg}\n'
        print(line, end='', flush=True)
        try:
            if _in_event_loop():
                _db_writer.run(_append_log, self.pk, line)
            else:
                _append_log(self.pk, line)
        except Exception:
            # Never let logging break a download.
            traceback.print_exc()


def assessee_folder(a: Assessee) -> Path:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '', a.name or '').strip() or a.pan
    return settings.DOWNLOADS_ROOT / name


def run_job(pk):
    job = Job.objects.select_related('assessee').get(pk=pk)
    a = job.assessee
    log = JobLog(pk)
    out_dir = assessee_folder(a)
    out_dir.mkdir(parents=True, exist_ok=True)
    Job.objects.filter(pk=pk).update(out_dir=str(out_dir))

    log(f'Starting AIS for all financial years ({job.fmt}) for {a.name or a.pan}')
    stored_dob = a.dob

    def save_dob(d):
        def _save():
            if Assessee.objects.filter(pk=a.pk, dob='').update(dob=d, dob_source='portal'):
                log('Saved the date of birth to this assessee')
        _db_writer.run(_save) if _in_event_loop() else _save()

    result = portal.run(pan=a.pan, password=a.password, fmt=job.fmt,
                        out_dir=out_dir, known_dob=stored_dob, log=log, on_dob=save_dob)

    if result.dob and stored_dob and result.dob != stored_dob:
        log('Note: the portal shows a different date of birth than the one saved; trying both')

    candidates = unlock.password_candidates(a.pan, [result.dob, stored_dob])
    final = []
    for f in result.saved:
        final += _postprocess(Path(f), out_dir, candidates, log)

    if job.make_zip and final:
        zip_path = out_dir / f'{a.pan}_{datetime.now():%Y-%m-%d_%H-%M-%S}.zip'
        with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as zf:
            for f in final:
                zf.write(f, arcname=f.name)
        log(f'Created {zip_path.name}')
        final.append(zip_path)

    if result.failed:
        status = Job.PARTIAL if final else Job.FAILED
        error = 'Not downloaded: ' + ', '.join(result.failed)
    else:
        status, error = Job.DONE, ''
    Job.objects.filter(pk=pk).update(status=status, error=error, files=[str(f) for f in final],
                                     finished_at=timezone.now())
    log({Job.DONE: 'Done.', Job.PARTIAL: 'Finished with some failures.',
         Job.FAILED: 'Failed.'}[status])
    if final:
        subprocess.run(['open', str(out_dir)], check=False)


def _postprocess(path: Path, out_dir: Path, candidates, log):
    """Unlock / extract / check one downloaded file. Returns final paths."""
    if not path.exists():
        return []
    ext = path.suffix.lower()
    if ext == '.pdf':
        unlock.unlock_pdf(path, candidates, log)
        return [path]
    if ext == '.zip':
        extracted = unlock.extract_zip(path, out_dir, candidates, log)
        if extracted is None:
            return [path]
        path.unlink()
        out = []
        for f in extracted:
            # Name extracted files after the download so they stay identifiable.
            renamed = f.with_name(f'{path.stem}{f.suffix.lower()}') if len(extracted) == 1 else f
            if renamed != f:
                f.replace(renamed)
            out += _postprocess(renamed, out_dir, candidates, log)
        return out
    if ext == '.json':
        unlock.describe_json(path, log)
    return [path]
