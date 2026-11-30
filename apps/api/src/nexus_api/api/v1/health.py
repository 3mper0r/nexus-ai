"""Liveness and readiness probes.

* Liveness answers "is the process able to serve HTTP?" It never touches
  dependencies, so a database outage does not cause an orchestrator to restart
  healthy API processes.
* Readiness answers "can this instance do useful work right now?" It checks the
  database with a bounded timeout and whether the embedding model is loaded, and
  returns 503 when either is unavailable.
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Request, Response, status
from pydantic import BaseModel

from nexus_api.api.deps import EmbedderProviderDep, EngineDep, SettingsDep
from nexus_api.db.health import FailureReason, check_database

router = APIRouter(prefix="/health", tags=["health"])


class LivenessResponse(BaseModel):
    status: Literal["ok"]


class DependencyCheck(BaseModel):
    status: Literal["up", "down"]
    latency_ms: float | None = None
    error: FailureReason | Literal["loading", "lost"] | None = None


class ReadinessResponse(BaseModel):
    status: Literal["ready", "not_ready"]
    checks: dict[str, DependencyCheck]


@router.get("/live", summary="Liveness probe")
async def liveness() -> LivenessResponse:
    return LivenessResponse(status="ok")


@router.get(
    "/ready",
    summary="Readiness probe",
    responses={status.HTTP_503_SERVICE_UNAVAILABLE: {"model": ReadinessResponse}},
)
async def readiness(
    request: Request,
    response: Response,
    engine: EngineDep,
    settings: SettingsDep,
    embedder_provider: EmbedderProviderDep,
) -> ReadinessResponse:
    db = await check_database(engine, settings.db_health_timeout_seconds)
    database_check = DependencyCheck(
        status="up" if db.is_up else "down",
        latency_ms=db.latency_ms,
        error=db.failure,
    )
    model_state = embedder_provider.state
    model_check = DependencyCheck(
        status="up" if model_state == "ready" else "down",
        error=None
        if model_state == "ready"
        else ("loading" if model_state == "loading" else "unavailable"),
    )
    checks = {"database": database_check, "embedding_model": model_check}
    ready = db.is_up and model_state == "ready"
    # Production (M6 audit F3): not ready while the single-process lock is lost.
    process_lock = getattr(request.app.state, "process_lock", None)
    if process_lock is not None:
        checks["single_process_lock"] = DependencyCheck(
            status="up" if process_lock.held else "down",
            error=None if process_lock.held else "lost",
        )
        ready = ready and process_lock.held
    if not ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return ReadinessResponse(status="ready" if ready else "not_ready", checks=checks)
