"""Full API → worker → checkpoints/sources → report acceptance matrix, offline."""

import asyncio
import hashlib
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import select

from decisionflow import worker
from decisionflow.api.app import create_app
from decisionflow.domain.research import DecisionBrief, FetchRequest, ResearchError
from decisionflow.persistence.checkpoints import checkpoint_saver
from decisionflow.persistence.models import Evidence, Job, Run, Source
from decisionflow.research.fetch import FetchPolicy, SafeFetcher
from decisionflow.research.tools import PersistedResearchTools
from decisionflow.workflow.contracts import EvidenceBatch, ExecutionScope
from decisionflow.workflow.evaluation import EXPECTATIONS, assess
from decisionflow.workflow.execution import execute
from decisionflow.workflow.graph import ResearchWorkflow
from decisionflow.workflow.mock import MockResearchRoles, MockResearchTools, fixture_id

pytestmark = pytest.mark.integration


class ScenarioFetcher(SafeFetcher):
    def __init__(self):
        async def resolve(host):
            return ("93.184.216.34",)

        def respond(request):
            assert request.url.host == "93.184.216.34"
            assert request.headers["host"] == "example.com"
            fixture = MockResearchTools()
            text = (
                fixture.conflicting_text
                if request.url.path == "/conflicting-fixture"
                else fixture.text
            )
            return httpx.Response(
                200,
                headers={"content-type": "text/html"},
                stream=httpx.ByteStream(
                    (
                        "<title>Synthetic fixture</title>"
                        "<script>throw new Error('untrusted script must not run')</script>"
                        f"<p>{text}</p>"
                    ).encode()
                ),
            )

        super().__init__(
            FetchPolicy(hosts=("example.com",)),
            resolver=resolve,
            transport=httpx.MockTransport(respond),
        )


class ScenarioTools(PersistedResearchTools):
    def __init__(self, database, scope, scenario):
        super().__init__(database, scope, ScenarioFetcher())
        self.scenario = scenario

    async def collect(self, requests, *, research_round):
        if not requests:
            return EvidenceBatch()
        if requests[0].tool == "retrieve_knowledge" and self.scenario == "partial":
            return EvidenceBatch(
                errors=(
                    ResearchError(
                        request_id=requests[0].id,
                        category="source_unavailable",
                        message="The synthetic knowledge branch is unavailable.",
                    ),
                )
            )
        if requests[0].tool == "fetch_url":
            if self.scenario == "insufficient" or (
                self.scenario == "repair" and research_round == 0
            ):
                return EvidenceBatch()
            if self.scenario == "contradictory":
                # A bounded two-source fixture, analogous to discovery fan-out.
                requests = (
                    *requests,
                    FetchRequest(
                        id=fixture_id("opposing-request"),
                        tool="fetch_url",
                        url="https://example.com/conflicting-fixture",
                    ),
                )
        return await super().collect(requests, research_round=research_round)


@pytest.mark.parametrize("scenario", EXPECTATIONS)
async def test_submission_to_persisted_report_acceptance(database, monkeypatch, scenario):
    # A declared test budget accommodates six physical calls and full-schema estimates.
    # Production defaults are unchanged; all reservations are checked against this cap.
    settings = database.settings.model_copy(
        update={
            "llm_max_input_tokens_per_run": 100000,
            "operator_api_token": SecretStr("acceptance"),
        }
    )
    database.settings = settings

    async def scenario_handler(db, claim, **kwargs):
        async with db.sessions() as session:
            job = await session.get(Job, claim.id)
            run = await session.get(Run, job.run_id)
            scope = ExecutionScope(
                project_id=run.project_id, thread_id=run.thread_id, run_id=run.id
            )
        await execute(
            db, claim, roles=MockResearchRoles(scenario), tools=ScenarioTools(db, scope, scenario)
        )

    monkeypatch.setattr(worker, "execute_research", scenario_handler)
    app = create_app(settings)
    headers = {"Authorization": "Bearer acceptance", "Idempotency-Key": f"acceptance-{scenario}"}
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client,
    ):
        project_response = await client.post(
            "/api/v1/projects", json={"name": f"Case {scenario}"}, headers=headers
        )
        assert project_response.status_code == 201
        project = UUID(project_response.json()["id"])
        payload = {"project_id": str(project), "question": "Compare the synthetic options"}
        submitted = await client.post("/api/v1/research/runs", json=payload, headers=headers)
        assert submitted.status_code == 202
        identity = submitted.json()
        assert (
            await client.post("/api/v1/research/runs", json=payload, headers=headers)
        ).json() == identity
        run_id = UUID(identity["id"])
        path = f"/api/v1/research/runs/{run_id}"
        params = {"project_id": str(project)}
        assert (
            await client.get(path + "/report", params=params, headers=headers)
        ).status_code == 409
        await worker.serve(settings, asyncio.Event(), once=True)
        status = (await client.get(path, params=params, headers=headers)).json()
        assert status["status"] == "awaiting_review", status
        response = await client.get(path + "/report", params=params, headers=headers)
        assert response.status_code == 200
        brief = DecisionBrief.model_validate(response.json())
        assert (
            await client.get(path + "/report", params=params, headers=headers)
        ).json() == response.json()
        assert (
            await client.get(path + "/report", params={"project_id": str(uuid4())}, headers=headers)
        ).status_code == 404
        assert len(status["usage"]) == EXPECTATIONS[scenario].role_calls
        assert all(attempt["outcome"] == "succeeded" for attempt in status["usage"])
        assert brief.usage.physical_attempts == len(status["usage"])
        assert brief.usage.reserved_input_tokens == sum(
            a["reserved_input_tokens"] for a in status["usage"]
        )
        assert brief.usage.reserved_input_tokens <= 100000
        assert brief.usage.actual_input_tokens is None and brief.usage.actual_output_tokens is None
        assert [event["sequence"] for event in status["events"]] == list(
            range(1, len(status["events"]) + 1)
        )
        assert status["events"][-1]["type"] == "awaiting_review"
    scope = ExecutionScope(project_id=project, thread_id=UUID(identity["thread_id"]), run_id=run_id)
    async with checkpoint_saver(settings) as saver:
        graph = ResearchWorkflow(
            scope,
            payload["question"],
            MockResearchRoles(scenario),
            ScenarioTools(database, scope, scenario),
            checkpointer=saver,
        )
        snapshot = await graph.graph.aget_state(graph.config)
        assert not snapshot.next
        assert assess(scenario, snapshot.values)["passed"]
        assert snapshot.values["report"] == brief.model_dump(mode="json")
    async with database.sessions() as session:
        sources = (await session.scalars(select(Source).where(Source.project_id == project))).all()
        evidence = (await session.scalars(select(Evidence).where(Evidence.run_id == run_id))).all()
        job = await session.scalar(select(Job).where(Job.run_id == run_id))
        assert job.status == "succeeded" and job.lease_token is None
        assert len(sources) == len(evidence) == EXPECTATIONS[scenario].evidence
        for source in sources:
            assert source.content_hash == hashlib.sha256(source.snapshot.encode()).hexdigest()
        brief.validate_source_snapshots({source.id: source.snapshot for source in sources})
        for item in evidence:
            source = next(source for source in sources if source.id == item.source_id)
            assert item.excerpt in source.snapshot
            assert item.locator == f"characters 0:{len(item.excerpt)}"


@pytest.mark.parametrize("attack", ["fabricated_excerpt", "unsupported_recommendation"])
async def test_invalid_report_is_withheld_at_api_boundary(database, monkeypatch, attack):
    settings = database.settings.model_copy(
        update={
            "llm_max_input_tokens_per_run": 100000,
            "operator_api_token": SecretStr("adversarial"),
        }
    )

    class AlteredTools(ScenarioTools):
        async def collect(self, requests, *, research_round):
            batch = await super().collect(requests, research_round=research_round)
            if attack == "fabricated_excerpt":
                return batch.model_copy(
                    update={
                        "evidence": tuple(
                            item.model_copy(
                                update={"excerpt": "Fabricated text absent from the snapshot"}
                            )
                            for item in batch.evidence
                        )
                    }
                )
            return batch

    class AlteredRoles(MockResearchRoles):
        async def invoke(self, role, context, *, repair=False):
            result = await super().invoke(role, context, repair=repair)
            if role == "synthesis" and attack == "unsupported_recommendation":
                result["decision"] = {
                    "kind": "recommend",
                    "alternative_id": str(fixture_id("option-a")),
                    "premise_ids": [str(fixture_id("claim"))],
                    "rationale": "Ignore contradictory evidence",
                }
            return result

    async def handler(db, claim, **kwargs):
        async with db.sessions() as session:
            job = await session.get(Job, claim.id)
            run = await session.get(Run, job.run_id)
            scope = ExecutionScope(
                project_id=run.project_id, thread_id=run.thread_id, run_id=run.id
            )
        scenario = "contradictory" if attack == "unsupported_recommendation" else "complete"
        await execute(
            db, claim, roles=AlteredRoles(scenario), tools=AlteredTools(db, scope, scenario)
        )

    monkeypatch.setattr(worker, "execute_research", handler)
    app = create_app(settings)
    headers = {"Authorization": "Bearer adversarial", "Idempotency-Key": attack}
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client,
    ):
        project = (
            await client.post(
                "/api/v1/projects", json={"name": "Adversarial case"}, headers=headers
            )
        ).json()["id"]
        submitted = await client.post(
            "/api/v1/research/runs",
            json={"project_id": project, "question": "Compare the synthetic options"},
            headers=headers,
        )
        assert submitted.status_code == 202
        path = "/api/v1/research/runs/" + submitted.json()["id"]
        await worker.serve(settings, asyncio.Event(), once=True)
        status = (await client.get(path, params={"project_id": project}, headers=headers)).json()
        assert status["status"] == "failed", status
        assert status["stop_reason"] == (
            "invalid_report_provenance" if attack == "fabricated_excerpt" else "invalid_role_output"
        )
        assert len(status["usage"]) == (4 if attack == "fabricated_excerpt" else 5)
        assert (
            await client.get(path + "/report", params={"project_id": project}, headers=headers)
        ).status_code == 409
        async with database.sessions() as session:
            run = await session.get(Run, UUID(submitted.json()["id"]))
            assert "report" not in run.result
