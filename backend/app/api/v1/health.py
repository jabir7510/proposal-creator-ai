from typing import Annotated

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel

from app.services.health import Check, default_checks, run_checks

router = APIRouter(prefix="/health", tags=["health"])


class Health(BaseModel):
    status: str
    checks: dict[str, str] = {}


@router.get("/live", response_model=Health)
async def live() -> Health:
    return Health(status="ok")


@router.get("/ready", response_model=Health, responses={503: {"model": Health}})
async def ready(
    response: Response, checks: Annotated[dict[str, Check], Depends(default_checks)]
) -> Health:
    results = await run_checks(checks)
    healthy = all(v == "ok" for v in results.values())
    if not healthy:
        response.status_code = 503
    return Health(status="ok" if healthy else "degraded", checks=results)
