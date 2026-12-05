"""Admin: view and edit client companies, see and revoke keys. Keys and webhook secrets are
created by the management commands, which print them once (the admin never shows a secret)."""

from django import forms
from django.contrib import admin, messages

from . import registration
from .models import ApiClient, ApiKey


class ApiKeyInline(admin.TabularInline):
    model = ApiKey
    extra = 0
    can_delete = False
    fields = ["prefix", "name", "created_at", "last_used_at", "revoked_at"]
    readonly_fields = fields

    def has_add_permission(self, request, obj=None):
        return False                      # issue keys with: manage.py issue_api_key


class ApiClientForm(forms.ModelForm):
    class Meta:
        model = ApiClient
        exclude = ["webhook_secret_encrypted"]

    def clean_webhook_url(self):
        try:
            return registration.validate_webhook_url(self.cleaned_data.get("webhook_url"))
        except registration.RegistrationError as e:
            raise forms.ValidationError(e.message) from e


@admin.register(ApiClient)
class ApiClientAdmin(admin.ModelAdmin):
    form = ApiClientForm
    list_display = ["name", "slug", "is_active", "rate_limit_per_minute", "daily_quota", "webhook_url", "created_at"]
    list_filter = ["is_active"]
    search_fields = ["name", "slug"]
    exclude = ["webhook_secret_encrypted"]
    readonly_fields = ["workspace", "created_at", "updated_at"]
    inlines = [ApiKeyInline]


@admin.register(ApiKey)
class ApiKeyAdmin(admin.ModelAdmin):
    list_display = ["prefix", "client", "name", "created_at", "last_used_at", "revoked_at"]
    list_filter = ["client"]
    search_fields = ["prefix", "client__slug"]
    readonly_fields = ["client", "prefix", "key_hash", "created_at", "last_used_at", "revoked_at"]
    actions = ["revoke"]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False                      # revoke instead: keeps the history

    @admin.action(description="Revoke selected keys")
    def revoke(self, request, queryset):
        for key in queryset:
            registration.revoke_key(key.prefix)
        messages.success(request, f"Revoked {queryset.count()} key(s).")
