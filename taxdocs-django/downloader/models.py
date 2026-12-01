from django.db import models

from . import crypto


class Assessee(models.Model):
    name = models.CharField(max_length=200, blank=True)
    pan = models.CharField('PAN', max_length=10, unique=True)
    password_enc = models.TextField()
    # DDMMYYYY. Optional: filled automatically from the portal when found.
    dob = models.CharField('Date of birth', max_length=8, blank=True)
    dob_source = models.CharField(max_length=20, blank=True)  # 'portal' or 'manual'
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['name', 'pan']

    def __str__(self):
        return self.name or self.pan

    @property
    def password(self) -> str:
        return crypto.decrypt(self.password_enc)

    @password.setter
    def password(self, value: str):
        self.password_enc = crypto.encrypt(value)

    @property
    def dob_display(self) -> str:
        d = self.dob
        return f'{d[:2]}/{d[2:4]}/{d[4:]}' if len(d) == 8 else ''


class Job(models.Model):
    QUEUED, RUNNING, DONE, PARTIAL, FAILED = 'queued', 'running', 'done', 'partial', 'failed'
    STATUS_CHOICES = [
        (QUEUED, 'Queued'),
        (RUNNING, 'Running'),
        (DONE, 'Done'),
        (PARTIAL, 'Partly done'),
        (FAILED, 'Failed'),
    ]
    FORMAT_CHOICES = [
        ('JSON', 'JSON (encrypted; opens in the AIS Utility)'),
        ('PDF', 'PDF (readable; unlocked automatically)'),
    ]
    FINISHED = (DONE, PARTIAL, FAILED)

    assessee = models.ForeignKey(Assessee, on_delete=models.CASCADE, related_name='jobs')
    documents = models.JSONField(default=list)       # ["AIS"] (older jobs may list TIS / 26AS)
    fmt = models.CharField(max_length=4, choices=FORMAT_CHOICES, default='JSON')
    make_zip = models.BooleanField(default=False)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=QUEUED)
    log = models.TextField(blank=True)
    files = models.JSONField(default=list)           # absolute paths of final files
    out_dir = models.TextField(blank=True)
    error = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']

    @property
    def is_finished(self):
        return self.status in self.FINISHED
