from django.contrib import admin

from .models import FetchJob


@admin.register(FetchJob)
class FetchJobAdmin(admin.ModelAdmin):
    list_display = ["id", "client", "service", "pan", "run", "created_at", "finished_at", "files_expire_at",
                    "files_deleted_at"]
    list_filter = ["service", "client"]
    search_fields = ["pan", "reference_id", "id"]
    exclude = ["password_fingerprint"]
    readonly_fields = [f.name for f in FetchJob._meta.fields if f.name != "password_fingerprint"]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
