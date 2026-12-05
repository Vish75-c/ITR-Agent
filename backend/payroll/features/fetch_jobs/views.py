"""HTTP adapters: parse, call one use case, shape the response. No business rules here."""

from django.conf import settings
from django.http import FileResponse
from rest_framework import status
from rest_framework.response import Response

from payroll.features.api_access.errors import ApiError
from payroll.features.api_access.http import ApiView

from .delete_files import DeleteJobFiles
from .download_file import DownloadJobFile
from .gateway import TaxFetchGateway
from .get_job import GetJob
from .presenter import JobPresenter
from .submit_job import SubmitFetchJob

MAX_IDEMPOTENCY_KEY = 100


def _presenter():
    return JobPresenter(settings.PUBLIC_API.get("BASE_URL", ""))


class SubmitJobView(ApiView):
    """POST /api/v1/<service>: queue a job. 202 for a new job; 200 when an Idempotency-Key
    replays an earlier one (same body as GET /jobs/{id})."""

    spec = None                          # a catalog.ServiceSpec, given in urls.py

    def post(self, request):
        body = self.spec.request_serializer(data=request.data)
        body.is_valid(raise_exception=True)
        key = request.headers.get("Idempotency-Key", "").strip()
        if len(key) > MAX_IDEMPOTENCY_KEY:
            raise ApiError("invalid_request", f"Idempotency-Key is longer than {MAX_IDEMPOTENCY_KEY} characters.")
        gateway = TaxFetchGateway()
        submission = SubmitFetchJob(gateway).execute(self.principal, self.spec, body.validated_data, key)
        presenter = _presenter()
        job_body = GetJob(gateway, presenter).present(submission.job)
        return Response({**job_body, "links": presenter.links(submission.job)},
                        status=status.HTTP_202_ACCEPTED if submission.created else status.HTTP_200_OK)


class JobView(ApiView):
    """GET /api/v1/jobs/{id}"""

    def get(self, request, job_id):
        return Response(GetJob(TaxFetchGateway(), _presenter()).execute(self.principal, job_id))


class JobFileView(ApiView):
    """GET /api/v1/jobs/{id}/files/{file_id}: the file itself."""

    def get(self, request, job_id, file_id):
        path, name = DownloadJobFile(TaxFetchGateway()).execute(self.principal, job_id, file_id)
        response = FileResponse(open(path, "rb"), as_attachment=True, filename=name)
        response["Cache-Control"] = "no-store"
        return response


class JobFilesView(ApiView):
    """DELETE /api/v1/jobs/{id}/files: delete the files now instead of after 3 hours."""

    def delete(self, request, job_id):
        gateway = TaxFetchGateway()
        deleted = DeleteJobFiles(gateway, gateway).execute(self.principal, job_id)
        return Response({"job_id": str(job_id), "files_deleted": True, "count": deleted})
