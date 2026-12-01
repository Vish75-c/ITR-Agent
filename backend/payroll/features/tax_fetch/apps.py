from django.apps import AppConfig


class TaxFetchConfig(AppConfig):
    name = "payroll.features.tax_fetch"
    label = "tax_fetch"
    verbose_name = "Tax fetch (AIS and filed ITRs)"
