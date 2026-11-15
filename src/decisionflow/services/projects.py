"""Project-scoped writes; routes do not own transaction logic."""

from uuid import UUID

from decisionflow.persistence.database import Database
from decisionflow.persistence.models import Project, Thread


class ProjectNotFound(LookupError):
    pass


async def create_project(database: Database, name: str, description: str) -> Project:
    async with database.sessions.begin() as session:
        project = Project(name=name, description=description)
        session.add(project)
        await session.flush()
        return project


async def create_thread(database: Database, project_id: UUID, title: str) -> Thread:
    async with database.sessions.begin() as session:
        if await session.get(Project, project_id) is None:
            raise ProjectNotFound
        thread = Thread(project_id=project_id, title=title)
        session.add(thread)
        await session.flush()
        return thread
