"""Tests for everything that can be checked without the live portal."""
import json
import shutil
import tempfile
from pathlib import Path
from unittest import mock

import pikepdf
import pyzipper
from django.test import TestCase, TransactionTestCase, override_settings

from . import dob, jobs, portal, unlock
from .models import Assessee, Job


def _log(_msg):
    pass


class DobTests(TestCase):
    def test_normalize_shapes(self):
        for raw in ['1988-09-02', '1988-09-02T00:00:00.000+05:30', '02/09/1988', '02-09-1988',
                    '02-Sep-1988', '2 September 1988', '02091988', '19880902']:
            self.assertEqual(dob.normalize_date(raw), '02091988', raw)

    def test_epoch_millis_in_ist(self):
        # 1988-09-01T18:30:00Z == 1988-09-02 00:00 IST
        self.assertEqual(dob.normalize_date(589141800000), '02091988')

    def test_rejects_non_dates(self):
        for raw in [None, True, '', 'Y', 'ABCDE1234F', '31-02-1990', '9999', '1234567']:
            self.assertIsNone(dob.normalize_date(raw), raw)

    def test_find_in_nested_json(self):
        data = {'header': {'x': 1}, 'userProfile': [{'pan': 'ABCDE1234F', 'dateOfBirth': '1988-09-02'}]}
        self.assertEqual(dob.find_dob(data), '02091988')

    def test_exact_key_wins_over_loose(self):
        data = {'dobUpdatedOn': '2023-01-05', 'dob': '02/09/1988'}
        self.assertEqual(dob.find_dob(data), '02091988')

    def test_ignores_flags(self):
        self.assertIsNone(dob.find_dob({'dobVerified': True, 'birthPlace': 'Jaipur'}))

    def test_text(self):
        self.assertEqual(dob.find_dob_in_text('PAN ABCDE1234F\nDate of Birth\n02-Sep-1988\n'), '02091988')
        self.assertEqual(dob.find_dob_in_text('Date of Birth/Incorporation : 02/09/1988'), '02091988')


class UnlockTests(TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.dir)

    def test_candidates(self):
        c = unlock.password_candidates('ABCDE1234F', ['02091988', None, '02091988'])
        self.assertEqual(c[:3], ['02091988', 'ABCDE1234F02091988', 'abcde1234f02091988'])
        self.assertEqual(len(c), len(set(c)))

    def test_unlock_pdf(self):
        f = self.dir / 'x.pdf'
        pdf = pikepdf.new()
        pdf.add_blank_page()
        pdf.save(f, encryption=pikepdf.Encryption(user='abcde1234f02091988', owner='o'))
        self.assertFalse(unlock.unlock_pdf(f, ['wrong'], _log))
        self.assertTrue(unlock.unlock_pdf(f, unlock.password_candidates('ABCDE1234F', ['02091988']), _log))
        pikepdf.open(f).close()  # opens without a password now

    def test_extract_locked_zip(self):
        z = self.dir / 'a.zip'
        with pyzipper.AESZipFile(z, 'w', encryption=pyzipper.WZ_AES) as zf:
            zf.setpassword(b'02091988')
            zf.writestr('../../evil/26AS.txt', 'hello^world')
        self.assertIsNone(unlock.extract_zip(z, self.dir, ['nope'], _log))
        out = unlock.extract_zip(z, self.dir, ['nope', '02091988'], _log)
        self.assertEqual(out, [self.dir / '26AS.txt'])  # path inside archive is stripped
        self.assertEqual(out[0].read_text(), 'hello^world')

    def test_describe_json(self):
        good, bad = self.dir / 'g.json', self.dir / 'b.json'
        good.write_text(json.dumps({'a': 1}))
        bad.write_bytes(b'\x00\x01encrypted')
        self.assertTrue(unlock.describe_json(good, _log))
        self.assertFalse(unlock.describe_json(bad, _log))


class AppTests(TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.override = override_settings(DOWNLOADS_ROOT=self.dir)
        self.override.enable()

    def tearDown(self):
        self.override.disable()
        shutil.rmtree(self.dir)

    def test_add_assessee_encrypts_password(self):
        r = self.client.post('/assessees/new/', {'name': 'Ramesh', 'pan': 'abcde1234f', 'password': 'S3cret!'})
        self.assertRedirects(r, '/')
        a = Assessee.objects.get()
        self.assertEqual(a.pan, 'ABCDE1234F')
        self.assertNotIn('S3cret', a.password_enc)
        self.assertEqual(a.password, 'S3cret!')
        self.assertEqual(a.dob, '')

    def test_edit_keeps_password_when_blank(self):
        a = Assessee(pan='ABCDE1234F')
        a.password = 'old'
        a.save()
        self.client.post(f'/assessees/{a.pk}/edit/', {'name': 'New', 'pan': 'ABCDE1234F', 'password': '', 'dob': '02/09/1988'})
        a.refresh_from_db()
        self.assertEqual((a.name, a.password, a.dob, a.dob_source), ('New', 'old', '02091988', 'manual'))

    def test_rejects_bad_pan(self):
        r = self.client.post('/assessees/new/', {'pan': 'ABC123', 'password': 'x'})
        self.assertContains(r, 'PAN must look like')

    def test_pages_render(self):
        a = Assessee(pan='ABCDE1234F', name='Ramesh')
        a.password = 'x'
        a.save()
        self.assertContains(self.client.get('/'), 'ABCDE1234F')
        self.assertContains(self.client.get(f'/assessees/{a.pk}/edit/'), 'Leave blank to keep')

    def test_job_runs_end_to_end_with_fake_portal(self):
        """The whole pipeline after the portal: DOB saved, ZIP extracted and
        unlocked, PDF unlocked, JSON checked, files served."""
        a = Assessee(pan='ABCDE1234F', name='Ramesh')
        a.password = 'pw'
        a.save()

        def fake_run(*, pan, password, fmt, out_dir, known_dob, log, on_dob):
            self.assertEqual((pan, password, known_dob), ('ABCDE1234F', 'pw', ''))
            on_dob('02091988')
            out_dir.mkdir(parents=True, exist_ok=True)
            ais = out_dir / 'ABCDE1234F_AIS_x.json'
            ais.write_text(json.dumps({'pan': pan, 'data': []}))
            z = out_dir / 'ABCDE1234F_26AS_x.zip'
            with pyzipper.AESZipFile(z, 'w', encryption=pyzipper.WZ_AES) as zf:
                zf.setpassword(b'02091988')
                zf.writestr('abc.txt', '26AS^data')
            tis = out_dir / 'ABCDE1234F_TIS_x.pdf'
            pdf = pikepdf.new()
            pdf.add_blank_page()
            pdf.save(tis, encryption=pikepdf.Encryption(user='abcde1234f02091988', owner='o'))
            return portal.PortalResult(saved=[ais, z, tis], dob='02091988', dob_source='portal data')

        job = Job.objects.create(assessee=a, documents=['AIS', 'TIS', '26AS'], fmt='JSON', make_zip=True,
                                 status=Job.RUNNING)
        with mock.patch.object(portal, 'run', fake_run), mock.patch.object(jobs.subprocess, 'run'):
            jobs.run_job(job.pk)

        job.refresh_from_db()
        a.refresh_from_db()
        self.assertEqual(job.status, Job.DONE, job.log)
        self.assertEqual((a.dob, a.dob_source), ('02091988', 'portal'))
        names = [Path(f).name for f in job.files]
        self.assertEqual(names[:3], ['ABCDE1234F_AIS_x.json', 'ABCDE1234F_26AS_x.txt', 'ABCDE1234F_TIS_x.pdf'])
        self.assertTrue(names[3].endswith('.zip'))
        self.assertEqual((self.dir / 'Ramesh' / 'ABCDE1234F_26AS_x.txt').read_text(), '26AS^data')
        self.assertFalse((self.dir / 'Ramesh' / 'ABCDE1234F_26AS_x.zip').exists())
        pikepdf.open(job.files[2]).close()

        s = self.client.get(f'/jobs/{job.pk}/status/').json()
        self.assertTrue(s['finished'])
        r = self.client.get(s['files'][1]['url'])
        self.assertEqual(b''.join(r.streaming_content), b'26AS^data')
        self.assertEqual(self.client.get(f'/jobs/{job.pk}/files/9/').status_code, 404)

    def test_partial_failure(self):
        a = Assessee(pan='ABCDE1234F')
        a.password = 'pw'
        a.save()

        def fake_run(**kw):
            f = kw['out_dir'] / 'ABCDE1234F_AIS_x.json'
            kw['out_dir'].mkdir(parents=True, exist_ok=True)
            f.write_text('{}')
            return portal.PortalResult(saved=[f], failed=['26AS'])

        job = Job.objects.create(assessee=a, documents=['AIS', '26AS'], status=Job.RUNNING)
        with mock.patch.object(portal, 'run', fake_run), mock.patch.object(jobs.subprocess, 'run'):
            jobs.run_job(job.pk)
        job.refresh_from_db()
        self.assertEqual((job.status, job.error), (Job.PARTIAL, 'Not downloaded: 26AS'))

    def test_stale_jobs_marked_failed(self):
        a = Assessee(pan='ABCDE1234F')
        a.password = 'pw'
        a.save()
        j = Job.objects.create(assessee=a, documents=['AIS'], status=Job.RUNNING)
        jobs.recover_stale_jobs()
        j.refresh_from_db()
        self.assertEqual(j.status, Job.FAILED)


class LogInsidePlaywrightTests(TransactionTestCase):
    """Regression: the job log must work while Playwright's sync API is
    active (it runs an asyncio loop that makes Django refuse DB calls)."""

    def test_log_writes_while_playwright_running(self):
        from playwright.sync_api import sync_playwright
        a = Assessee(pan='ABCDE1234F')
        a.password = 'pw'
        a.save()
        job = Job.objects.create(assessee=a, documents=['AIS'], status=Job.RUNNING)
        log = jobs.JobLog(job.pk)
        with sync_playwright():
            log('inside playwright 1')
            log('inside playwright 2')
        log('after playwright')
        job.refresh_from_db()
        lines = [l.split('] ', 1)[1] for l in job.log.splitlines()]
        self.assertEqual(lines, ['inside playwright 1', 'inside playwright 2', 'after playwright'])
