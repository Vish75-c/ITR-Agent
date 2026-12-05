"""Request bodies for the three services. Passwords are write-only and never echoed."""

from rest_framework import serializers


class SubmitBase(serializers.Serializer):
    pan = serializers.RegexField(r"^[A-Za-z]{5}[0-9]{4}[A-Za-z]$",
                                 error_messages={"invalid": "Enter a valid PAN, e.g. ABCDE1234F."})
    password = serializers.CharField(write_only=True, trim_whitespace=False, max_length=200)
    consent_ref = serializers.CharField(max_length=200, help_text="your record of the taxpayer's consent")
    reference_id = serializers.CharField(max_length=100, required=False, allow_blank=True, default="")

    def validate_pan(self, value):
        return value.upper()


class AisMixin(serializers.Serializer):
    fy = serializers.RegexField(r"^\d{4}-\d{2}$", required=False, allow_null=True, default=None,
                                help_text="one financial year, e.g. 2025-26; default: the newest 3")

    def validate_fy(self, value):
        if value and (int(value[:4]) + 1) % 100 != int(value[5:7]):      # 2025-26, 2099-00
            raise serializers.ValidationError("Use consecutive years, e.g. 2025-26.")
        return value


class ReturnsMixin(serializers.Serializer):
    years = serializers.IntegerField(required=False, min_value=1, max_value=10, default=None, allow_null=True,
                                     help_text="newest N assessment years; default 3")


class AisRequest(AisMixin, SubmitBase):
    pass


class FiledReturnsRequest(ReturnsMixin, SubmitBase):
    pass


class AisAndFiledReturnsRequest(AisMixin, ReturnsMixin, SubmitBase):
    pass
