"""TAX_FETCH_WORKER=docker keeps every run on the Docker worker (run_tax_fetch refuses elsewhere)."""

import pytest
from django.core.management.base import CommandError

from payroll.features.tax_fetch.management.commands.run_tax_fetch import refuse_outside_docker


def test_docker_only_refuses_a_worker_outside_the_container():
    with pytest.raises(CommandError, match="Docker worker only"):
        refuse_outside_docker({"TAX_FETCH_WORKER": "docker"})


@pytest.mark.parametrize("env", [
    {"TAX_FETCH_WORKER": "docker", "TAX_FETCH_IN_DOCKER": "1"},   # the container itself
    {"TAX_FETCH_WORKER": "local"},
    {},
])
def test_other_setups_start(env):
    refuse_outside_docker(env)
