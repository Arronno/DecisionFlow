"""Minimal diagnostic run submission/status and deliberate quota resume."""

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator

from decisionflow.api.projects import database_for
from decisionflow.services import runs

router = APIRouter(prefix="/api/v1/runs", tags=["diagnostic runs"])
Key = Annotated[
    str, Header(alias="Idempotency-Key", min_length=1, max_length=120, pattern=r"^[A-Za-z0-9_-]+$")
]


class RunInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    project_id: UUID
    thread_id: UUID | None = None
    question: str = Field(min_length=1, max_length=4000)
    allow_live: bool = False

    @field_validator("question")
    @classmethod
    def no_nul(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("NUL characters are unsupported")
        return value


@router.post("", status_code=202)
async def submit(payload: RunInput, request: Request, key: Key) -> dict[str, str]:
    try:
        run = await runs.submit(
            database_for(request),
            payload.project_id,
            payload.question,
            key,
            payload.thread_id,
            payload.allow_live,
        )
    except runs.ScopedNotFound:
        raise HTTPException(404, "Project or thread not found") from None
    except runs.RunConflict as exc:
        raise HTTPException(409, str(exc)) from None
    return {"id": str(run.id), "thread_id": str(run.thread_id), "status": run.status}


@router.get("/{run_id}")
async def status(run_id: UUID, project_id: UUID, request: Request) -> dict[str, Any]:
    try:
        return await runs.read(database_for(request), project_id, run_id)
    except runs.ScopedNotFound:
        raise HTTPException(404, "Run not found") from None


@router.post("/{run_id}/resume", status_code=202)
async def resume(run_id: UUID, project_id: UUID, request: Request, key: Key) -> dict[str, str]:
    try:
        run = await runs.resume(database_for(request), project_id, run_id, key)
    except runs.ScopedNotFound:
        raise HTTPException(404, "Run not found") from None
    except runs.RunConflict as exc:
        raise HTTPException(409, str(exc)) from None
    return {"id": str(run.id), "status": run.status}
