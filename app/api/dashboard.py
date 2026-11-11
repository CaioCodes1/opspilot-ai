from dataclasses import asdict
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import AwareDatetime, BaseModel, Field
from sqlalchemy import Engine

from app.api.access import requires
from app.api.deps import get_engine
from app.domain.enums import Permission
from app.services import dashboard as service

router = APIRouter(prefix="/v1/dashboard", tags=["dashboard"])


class RunTimesOut(BaseModel):
    completed: int
    failed: int
    duration_p50_s: float | None = Field(description="Mediana, em segundos, do início ao fim.")
    duration_p95_s: float | None
    avg_tokens: float | None


class DashboardOut(BaseModel):
    """Só contagens: nenhum dado de cliente sai daqui, então qualquer papel pode ver."""

    generated_at: datetime
    since: datetime | None
    requests_by_status: dict[str, int]
    requests_by_channel: dict[str, int]
    finished: int = Field(description="Solicitações que já tiveram um desfecho, inclusive falha.")
    resolved_without_human: int = Field(
        description="Resolvidas sem nenhuma aprovação pedida. Encaminhadas não contam."
    )
    escalated_by_department: dict[str, int]
    approvals_by_status: dict[str, int]
    runs: RunTimesOut
    policy_denials: dict[str, int] = Field(description="Recusas do motor de política, por motivo.")


@router.get("")
@requires(Permission.DASHBOARD_READ)
def get_dashboard(
    engine: Annotated[Engine, Depends(get_engine)], since: AwareDatetime | None = None
) -> DashboardOut:
    return DashboardOut.model_validate(asdict(service.indicators(engine, since)))
