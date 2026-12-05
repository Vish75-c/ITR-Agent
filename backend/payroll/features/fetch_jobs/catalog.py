"""The services this API sells. Adding one = adding a ServiceSpec here (and a URL); nothing
else changes (open/closed)."""

from dataclasses import dataclass

from . import serializers as s
from .models import FetchJob


@dataclass(frozen=True)
class ServiceSpec:
    name: str                 # FetchJob.service and the public "service" field
    path: str                 # URL under /api/v1/
    run_kind: str             # the engine's FetchRun.kind
    request_serializer: type
    param_names: tuple        # which validated fields go to the engine

    def params(self, data):
        return {k: data.get(k) for k in self.param_names if data.get(k) is not None}


SERVICES = {spec.name: spec for spec in (
    ServiceSpec(FetchJob.Service.AIS, "ais", "ais", s.AisRequest, ("fy",)),
    ServiceSpec(FetchJob.Service.FILED_RETURNS, "filed-returns", "filed_returns", s.FiledReturnsRequest, ("years",)),
    ServiceSpec(FetchJob.Service.AIS_AND_FILED_RETURNS, "ais-and-filed-returns", "both",
                s.AisAndFiledReturnsRequest, ("fy", "years")),
)}
