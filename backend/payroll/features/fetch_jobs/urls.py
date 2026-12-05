from django.urls import path

from .catalog import SERVICES
from .views import JobFilesView, JobFileView, JobView, SubmitJobView

urlpatterns = [
    *[path(spec.path, SubmitJobView.as_view(spec=spec), name=f"api-submit-{spec.path}") for spec in SERVICES.values()],
    path("jobs/<uuid:job_id>", JobView.as_view(), name="api-job"),
    path("jobs/<uuid:job_id>/files", JobFilesView.as_view(), name="api-job-files"),
    path("jobs/<uuid:job_id>/files/<int:file_id>", JobFileView.as_view(), name="api-job-file"),
]
