"""Settings > Ports: every installed app's addresses and ports, for administrators."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Query
from starlette.concurrency import run_in_threadpool

from ctl.api import machine_view, models
from ctl.api.contracts import ContractRoute
from ctl.api.errors import ApiError
from ctl.api.security import Operator
from ctl.status import ports

ROOT = Path(__file__).resolve().parents[3]
router = APIRouter(prefix="/api/v1", tags=["ports"], route_class=ContractRoute)


@router.get("/ports", response_model=models.PortsResponse)
async def list_ports(admin: Operator, machine: str = Query(default="", max_length=60)) -> models.PortsResponse:
    """The apps on one machine (empty: home) and their ports."""
    machine_view.require_visible(machine, admin)
    try:
        return models.PortsResponse.model_validate(await run_in_threadpool(ports.report, ROOT, machine))
    except LookupError:
        raise ApiError(404, "There is no such machine.", code="machine_not_found") from None
