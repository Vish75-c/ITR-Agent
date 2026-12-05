from rest_framework import serializers

from ..models import STAFF_WORKSPACE, AuditEvent, FetchedFile, FetchRun, FiledReturn, HumanRequest, RunStep, TaxCustomer


class TaxCustomerSerializer(serializers.ModelSerializer):
    has_consent = serializers.BooleanField(read_only=True)
    active_run = serializers.SerializerMethodField()

    class Meta:
        model = TaxCustomer
        fields = ["id", "pan", "name", "portal_url", "is_default_portal", "has_consent", "consent_given_at",
                  "consent_note", "consent_withdrawn_at", "login_blocked", "login_blocked_reason", "last_fetched_at",
                  "active_run", "created_at"]

    is_default_portal = serializers.BooleanField(read_only=True)

    def get_active_run(self, obj):
        run = next((r for r in obj.runs.all() if r.status in FetchRun.ACTIVE), None)
        return run.pk if run else None


class TaxCustomerCreateSerializer(serializers.Serializer):
    pan = serializers.RegexField(r"^[A-Za-z]{5}[0-9]{4}[A-Za-z]$")
    name = serializers.CharField(max_length=200, required=False, allow_blank=True,
                                 help_text="optional: read from the portal on the first run")
    password = serializers.CharField(write_only=True, trim_whitespace=False)
    consent_note = serializers.CharField(max_length=300, required=False, allow_blank=True,
                                         help_text="how the taxpayer gave consent (required if REQUIRE_CONSENT)")
    portal_url = serializers.CharField(max_length=300, required=False, allow_blank=True,
                                       help_text="the (mock) e-filing website; default: the local portal")


class PortalSerializer(serializers.Serializer):
    portal_url = serializers.CharField(max_length=300)


class PasswordSerializer(serializers.Serializer):
    password = serializers.CharField(write_only=True, trim_whitespace=False)


class RunStepSerializer(serializers.ModelSerializer):
    class Meta:
        model = RunStep
        fields = ["id", "step", "status", "detail", "seconds", "created_at"]


class HumanRequestSerializer(serializers.ModelSerializer):
    image_url = serializers.SerializerMethodField()
    pan = serializers.CharField(source="run.customer.pan", read_only=True)
    customer_name = serializers.CharField(source="run.customer.name", read_only=True)

    class Meta:
        model = HumanRequest
        fields = ["id", "run", "pan", "customer_name", "kind", "prompt", "status", "created_at", "expires_at",
                  "image_url"]

    def get_image_url(self, obj):
        return f"/api/tax-fetch/needs-you/{obj.pk}/image/" if obj.kind == "captcha" else None


class FetchRunSerializer(serializers.ModelSerializer):
    pan = serializers.CharField(source="customer.pan", read_only=True)
    customer_name = serializers.CharField(source="customer.name", read_only=True)
    requested_by = serializers.CharField(source="requested_by.username", read_only=True, default=None)
    seconds = serializers.FloatField(read_only=True)

    class Meta:
        model = FetchRun
        fields = ["id", "customer", "pan", "customer_name", "portal_url", "kind", "params", "status", "stage",
                  "requested_by",
                  "created_at", "started_at", "finished_at", "seconds", "error_code", "error_message",
                  "llm_calls", "summary", "screenshot_url"]

    screenshot_url = serializers.SerializerMethodField()

    def get_screenshot_url(self, obj):
        return f"/api/tax-fetch/runs/{obj.pk}/screenshot/" if obj.screenshot_path else None


class FetchRunDetailSerializer(FetchRunSerializer):
    steps = RunStepSerializer(many=True, read_only=True)
    waiting_for = serializers.SerializerMethodField()
    files = serializers.SerializerMethodField()

    class Meta(FetchRunSerializer.Meta):
        fields = FetchRunSerializer.Meta.fields + ["steps", "waiting_for", "files"]

    def get_waiting_for(self, obj):
        hr = next((h for h in obj.human_requests.all() if h.is_open), None)
        return HumanRequestSerializer(hr).data if hr else None

    def get_files(self, obj):
        return FetchedFileSerializer(obj.files.all(), many=True).data


class FetchRunCreateSerializer(serializers.Serializer):
    # Staff runs are for staff customers only (API workspaces queue their own runs).
    customer = serializers.PrimaryKeyRelatedField(queryset=TaxCustomer.objects.filter(workspace=STAFF_WORKSPACE))
    kind = serializers.ChoiceField(choices=FetchRun.Kind.choices)
    fy = serializers.RegexField(r"^\d{4}-\d{2}$", required=False, allow_null=True)
    years = serializers.IntegerField(required=False, min_value=0, max_value=50, default=0)  # 0 = TAX_FETCH_RETURN_YEARS (3)


class FetchedFileSerializer(serializers.ModelSerializer):
    download_url = serializers.SerializerMethodField()
    filename = serializers.SerializerMethodField()

    class Meta:
        model = FetchedFile
        fields = ["id", "kind", "period", "filename", "portal_filename", "size", "sha256", "downloaded_at",
                  "last_confirmed_at", "filed_return", "run", "download_url"]

    def get_download_url(self, obj):
        return f"/api/tax-fetch/files/{obj.pk}/download/"

    def get_filename(self, obj):
        return obj.path.rsplit("/", 1)[-1]


class FiledReturnSerializer(serializers.ModelSerializer):
    files = FetchedFileSerializer(many=True, read_only=True)

    class Meta:
        model = FiledReturn
        fields = ["id", "customer", "pan", "assessment_year", "itr_form", "filing_type", "filing_date", "ack_no",
                  "status", "run", "first_seen_at", "last_seen_at", "files"]


class AuditEventSerializer(serializers.ModelSerializer):
    class Meta:
        model = AuditEvent
        fields = ["id", "at", "actor_label", "action", "pan", "customer", "run", "file", "file_path", "sha256",
                  "detail"]
