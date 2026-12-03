"""Validated project and thread HTTP contracts."""

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator

from decisionflow.persistence.database import Database
from decisionflow.services import projects

router = APIRouter(prefix="/api/v1/projects", tags=["projects"])


class ProjectInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=10000)

    @field_validator("name", "description")
    @classmethod
    def no_nul(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("NUL characters are unsupported")
        return value


class ThreadInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=200)

    @field_validator("title")
    @classmethod
    def no_nul(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("NUL characters are unsupported")
        return value


class ProjectOutput(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    name: str
    description: str
    created_at: datetime


class ThreadOutput(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    project_id: UUID
    title: str
    created_at: datetime


def database_for(request: Request) -> Database:
    database: Database | None = getattr(request.app.state, "database", None)
    if database is None:
        raise HTTPException(503, "Database unavailable")
    return database


@router.post("", status_code=201, response_model=ProjectOutput)
async def create_project(payload: ProjectInput, request: Request) -> ProjectOutput:
    project = await projects.create_project(
        database_for(request), payload.name, payload.description
    )
    return ProjectOutput.model_validate(project)


@router.post("/{project_id}/threads", status_code=201, response_model=ThreadOutput)
async def create_thread(project_id: UUID, payload: ThreadInput, request: Request) -> ThreadOutput:
    try:
        thread = await projects.create_thread(database_for(request), project_id, payload.title)
    except projects.ProjectNotFound:
        raise HTTPException(404, "Project not found") from None
    return ThreadOutput.model_validate(thread)


@router.get("", response_model=list[ProjectOutput])
async def list_projects(request: Request, offset: int = 0, limit: int = 50) -> list[ProjectOutput]:
    from sqlalchemy import select

    from decisionflow.persistence.models import Project

    if offset < 0 or not 1 <= limit <= 100:
        raise HTTPException(422, "Invalid project page")
    async with database_for(request).sessions() as session:
        rows = (
            await session.scalars(
                select(Project)
                .order_by(Project.created_at.desc(), Project.id)
                .offset(offset)
                .limit(limit)
            )
        ).all()
    return [ProjectOutput.model_validate(row) for row in rows]
