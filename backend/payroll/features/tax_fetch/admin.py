from django.contrib import admin

from .models import AuditEvent, FetchedFile, FetchRun, FiledReturn, HumanRequest, RunStep, TaxCustomer


@admin.register(TaxCustomer)
class TaxCustomerAdmin(admin.ModelAdmin):
    list_display = ["pan", "name", "has_consent", "login_blocked", "last_fetched_at"]
    exclude = ["password_encrypted"]  # never shown, even encrypted
    readonly_fields = ["consent_given_at", "consent_withdrawn_at", "last_fetched_at"]


class RunStepInline(admin.TabularInline):
    model = RunStep
    extra = 0
    readonly_fields = ["step", "status", "detail", "seconds", "created_at"]
    can_delete = False


@admin.register(FetchRun)
class FetchRunAdmin(admin.ModelAdmin):
    list_display = ["id", "customer", "kind", "status", "stage", "created_at", "error_code"]
    list_filter = ["status", "kind"]
    inlines = [RunStepInline]
    readonly_fields = [f.name for f in FetchRun._meta.fields]


@admin.register(AuditEvent)
class AuditEventAdmin(admin.ModelAdmin):
    list_display = ["at", "actor_label", "action", "pan", "run", "file_path", "sha256"]
    list_filter = ["action"]

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def has_add_permission(self, request):
        return False


for model in (FiledReturn, FetchedFile, HumanRequest):
    admin.site.register(model)
