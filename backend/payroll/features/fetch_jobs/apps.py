from django.apps import AppConfig


class FetchJobsConfig(AppConfig):
    name = "payroll.features.fetch_jobs"
    label = "fetch_jobs"
    verbose_name = "Fetch jobs (public API)"

    def ready(self):
        from payroll.features.tax_fetch.signals import run_finished

        from . import lifecycle
        run_finished.connect(lifecycle.on_run_finished, dispatch_uid="fetch_jobs.on_run_finished")
