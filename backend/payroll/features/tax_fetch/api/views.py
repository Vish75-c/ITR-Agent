import json

from django.db.models import Prefetch
from django.http import FileResponse, Http404, HttpResponse
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from django.conf import settings

from .. import services
from ..models import STAFF_WORKSPACE, AuditEvent, FetchedFile, FetchRun, FiledReturn, HumanRequest, TaxCustomer
from . import serializers as s


def service_error(e):
    code = status.HTTP_409_CONFLICT if e.code in ("run_active", "duplicate_pan", "request_closed") \
        else status.HTTP_400_BAD_REQUEST
    return Response({"code": e.code, "error": e.message}, status=code)


class CustomerViewSet(viewsets.ReadOnlyModelViewSet):
    """GET list/detail; POST create (consent required); password, withdraw-consent, DELETE."""

    serializer_class = s.TaxCustomerSerializer
    # The staff app's own customers only; other workspaces (the client API) manage theirs.
    queryset = TaxCustomer.objects.filter(workspace=STAFF_WORKSPACE).prefetch_related("runs")

    def create(self, request):
        data = s.TaxCustomerCreateSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        try:
            c = services.add_customer(actor=request.user, **data.validated_data)
        except services.ServiceError as e:
            return service_error(e)
        return Response(s.TaxCustomerSerializer(c).data, status=status.HTTP_201_CREATED)

    def destroy(self, request, pk=None):
        services.delete_customer(self.get_object(), actor=request.user)
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=["post"])
    def password(self, request, pk=None):
        data = s.PasswordSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        services.update_password(self.get_object(), data.validated_data["password"], actor=request.user)
        return Response({"ok": True})

    @action(detail=True, methods=["post"])
    def portal(self, request, pk=None):
        data = s.PortalSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        try:
            c = services.change_portal(self.get_object(), data.validated_data["portal_url"], actor=request.user)
        except services.ServiceError as e:
            return service_error(e)
        return Response(s.TaxCustomerSerializer(c).data)

    @action(detail=False, methods=["get"])
    def portals(self, request):
        """Websites in use, for the add-customer form's suggestions (the local portal first)."""
        from ..models import default_portal_url
        urls = set(TaxCustomer.objects.filter(workspace=STAFF_WORKSPACE).values_list("portal_url", flat=True))
        default = default_portal_url()
        return Response({"default": default, "portals": [default] + sorted(urls - {default}),
                         "require_consent": services.consent_required()})

    @action(detail=True, methods=["post"], url_path="withdraw-consent")
    def withdraw_consent(self, request, pk=None):
        deleted = services.withdraw_consent(self.get_object(), actor=request.user)
        return Response({"ok": True, "files_deleted": deleted})


class RunViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    """GET list (?customer=, ?status=); GET detail with steps; POST to queue a run."""

    def get_queryset(self):
        qs = FetchRun.objects.select_related("customer", "requested_by")
        if self.action == "retrieve":
            qs = qs.prefetch_related("steps", "human_requests", "files")
        for field in ("customer", "status", "kind"):
            if self.request.query_params.get(field):
                qs = qs.filter(**{field: self.request.query_params[field]})
        return qs

    def get_serializer_class(self):
        return s.FetchRunDetailSerializer if self.action == "retrieve" else s.FetchRunSerializer

    @action(detail=True, methods=["get"])
    def screenshot(self, request, pk=None):
        run = self.get_object()
        root = settings.MEDIA_ROOT.resolve()
        path = (root / run.screenshot_path).resolve() if run.screenshot_path else None
        if not path or not path.is_relative_to(root) or not path.is_file():
            raise Http404
        return FileResponse(open(path, "rb"), content_type="image/png")

    def create(self, request):
        data = s.FetchRunCreateSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        v = data.validated_data
        try:
            run = services.request_run(v["customer"], v["kind"], actor=request.user, fy=v.get("fy"),
                                       years=v.get("years", 0))
        except services.ServiceError as e:
            return service_error(e)
        return Response(s.FetchRunSerializer(run).data, status=status.HTTP_201_CREATED)


class NeedsYouViewSet(mixins.ListModelMixin, viewsets.GenericViewSet):
    """The "Needs you" inbox: CAPTCHAs and OTPs waiting for a person."""

    serializer_class = s.HumanRequestSerializer

    def get_queryset(self):
        return [h for h in HumanRequest.objects.select_related("run__customer")
                .filter(status=HumanRequest.Status.WAITING) if h.is_open]

    @action(detail=True, methods=["get"])
    def image(self, request, pk=None):
        hr = HumanRequest.objects.filter(pk=pk, kind="captcha").first()
        if hr is None or not hr.image or not hr.is_open:
            raise Http404
        return HttpResponse(bytes(hr.image), content_type="image/png", headers={"Cache-Control": "no-store"})

    @action(detail=True, methods=["post"])
    def answer(self, request, pk=None):
        try:
            services.answer_human_request(pk, request.data.get("answer"), actor=request.user)
        except HumanRequest.DoesNotExist:
            raise Http404
        except services.ServiceError as e:
            return service_error(e)
        return Response({"ok": True})


class FiledReturnViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = s.FiledReturnSerializer

    def get_queryset(self):
        qs = FiledReturn.objects.prefetch_related(Prefetch("files", FetchedFile.objects.order_by("-downloaded_at")))
        if self.request.query_params.get("customer"):
            qs = qs.filter(customer=self.request.query_params["customer"])
        return qs


class FileViewSet(viewsets.ReadOnlyModelViewSet):
    """File records; /download/ streams the file to a signed-in user and logs it."""

    serializer_class = s.FetchedFileSerializer

    def get_queryset(self):
        qs = FetchedFile.objects.all()
        for field in ("customer", "kind", "period", "run"):
            if self.request.query_params.get(field):
                qs = qs.filter(**{field: self.request.query_params[field]})
        return qs

    @action(detail=True, methods=["get"])
    def download(self, request, pk=None):
        f = self.get_object()
        root = settings.MEDIA_ROOT.resolve()
        path = (root / f.path).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise Http404("File missing on disk.")
        services.audit(AuditEvent.Action.FILE_OPENED, actor=request.user, customer=f.customer, file=f)
        return FileResponse(open(path, "rb"), as_attachment=True, filename=path.name)

    @action(detail=True, methods=["get"])
    def content(self, request, pk=None):
        """The parsed contents of a JSON file (AIS or filed-return data), for on-screen views."""
        f = self.get_object()
        if not f.path.endswith(".json"):
            return Response({"code": "not_json", "error": "Only JSON files can be shown on screen."}, status=400)
        root = settings.MEDIA_ROOT.resolve()
        path = (root / f.path).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise Http404("File missing on disk.")
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (UnicodeDecodeError, ValueError):
            # The live portal's AIS JSON is encrypted; it opens only in the AIS Utility.
            return Response({"code": "encrypted", "error": "This AIS file is the portal's encrypted JSON. "
                             "Download it and open it in the AIS Utility."}, status=400)
        services.audit(AuditEvent.Action.FILE_OPENED, actor=request.user, customer=f.customer, file=f, view="screen")
        return Response({"file": s.FetchedFileSerializer(f).data, "data": data})


class AuditViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = s.AuditEventSerializer

    def get_queryset(self):
        qs = AuditEvent.objects.all()
        for field in ("customer", "run", "action", "pan"):
            if self.request.query_params.get(field):
                qs = qs.filter(**{field: self.request.query_params[field]})
        return qs[:500]
