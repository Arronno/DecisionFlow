"""Persisted tools bound to a server-selected project/run; no model-selected scope."""

import hashlib
import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from urllib.parse import quote
from uuid import UUID

import httpx
from sqlalchemy import select, text

from decisionflow.config import Settings
from decisionflow.domain.research import (
    DiscoveryRequest,
    EvidenceRef,
    FetchRequest,
    ResearchError,
    SourceReference,
    ToolRequest,
)
from decisionflow.persistence.database import Database
from decisionflow.persistence.models import Evidence, Run, Source
from decisionflow.research.fetch import FetchPolicy, ResearchFailure, SafeFetcher
from decisionflow.workflow.contracts import EvidenceBatch, ExecutionScope


class PersistedResearchTools:
    def __init__(
        self,
        database: Database,
        scope: ExecutionScope,
        fetcher: SafeFetcher,
        *,
        cache_seconds: int = 3600,
        curated_urls: tuple[str, ...] = (),
    ) -> None:
        if not 0 <= cache_seconds <= 86400 or len(curated_urls) > 16:
            raise ValueError("Invalid research cache or curated index limits")
        for url in curated_urls:
            fetcher.policy.canonical(url)
        self.database = database
        self.scope = scope
        self.fetcher = fetcher
        self.cache_seconds = cache_seconds
        self.curated_urls = curated_urls

    @classmethod
    def from_settings(
        cls,
        database: Database,
        scope: ExecutionScope,
        settings: Settings,
    ) -> "PersistedResearchTools":
        return cls(
            database,
            scope,
            SafeFetcher(
                FetchPolicy(
                    hosts=settings.research_allowed_hosts,
                    max_bytes=settings.research_max_bytes,
                    max_characters=settings.research_max_characters,
                    timeout_seconds=settings.research_timeout_seconds,
                )
            ),
            cache_seconds=settings.research_cache_seconds,
            curated_urls=settings.research_curated_urls,
        )

    async def _authorize(self) -> None:
        async with self.database.sessions() as session:
            run = await session.scalar(
                select(Run.id).where(
                    Run.id == self.scope.run_id,
                    Run.project_id == self.scope.project_id,
                    Run.thread_id == self.scope.thread_id,
                )
            )
            if run is None:
                raise PermissionError("Research execution scope does not exist")

    def _curated(self, query: str) -> tuple[str, ...]:
        return tuple(
            url
            for url in self.curated_urls
            if any(word in url.lower() for word in query.lower().split())
        )[:2]

    async def discover(self, query: str) -> tuple[str, ...]:
        """Curated index matches plus at most two Wikipedia title results.

        Search snippets are not evidence. Only subsequently fetched article snapshots
        may supply citations. API endpoint and result count are operator-owned.
        """
        await self._authorize()
        if not query.strip() or len(query) > 200:
            raise ResearchFailure("invalid_tool", "Invalid discovery query")
        curated = self._curated(query)
        if "en.wikipedia.org" not in self.fetcher.policy.hosts:
            if curated:
                return curated
            raise ResearchFailure("policy_denied", "Wikipedia discovery is disabled by policy")
        endpoint = "https://en.wikipedia.org/w/api.php?" + str(
            httpx.QueryParams(
                {
                    "action": "query",
                    "list": "search",
                    "srsearch": query,
                    "srlimit": "2",
                    "format": "json",
                    "formatversion": "2",
                }
            )
        )
        download = await self.fetcher.download(endpoint, json=True)
        try:
            payload = json.loads(download.body)
            results = payload["query"]["search"]
            if not isinstance(results, list) or len(results) > 2:
                raise ValueError
            titles = [item["title"] for item in results]
            if any(not isinstance(title, str) or not title or len(title) > 200 for title in titles):
                raise ValueError
            urls = tuple(
                "https://en.wikipedia.org/wiki/" + quote(title.replace(" ", "_"), safe="")
                for title in titles
            )
        except (ValueError, KeyError, TypeError, UnicodeError, RecursionError):
            raise ResearchFailure(
                "source_unavailable", "Discovery returned an invalid response"
            ) from None
        return tuple(dict.fromkeys((*curated, *urls)))[:4]

    async def _source(self, value: str) -> tuple[EvidenceRef, SourceReference]:
        canonical = str(self.fetcher.policy.canonical(value))
        async with self.database.sessions() as session, session.begin():
            # Cross-process serialization gives retries and concurrent branches the same
            # evidence IDs without mutating a previously used source version.
            lock = int.from_bytes(
                hashlib.sha256(f"{self.scope.project_id}:{canonical}".encode()).digest()[:8],
                "big",
                signed=True,
            )
            await session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock})
            evidence = await session.scalar(
                select(Evidence)
                .join(Source, Evidence.source_id == Source.id)
                .where(
                    Evidence.project_id == self.scope.project_id,
                    Evidence.run_id == self.scope.run_id,
                    Source.canonical_url == canonical,
                )
            )
            if evidence is not None:
                source = await session.get(Source, evidence.source_id)
                assert source is not None
            else:
                now = datetime.now(UTC)
                source = await session.scalar(
                    select(Source)
                    .where(
                        Source.project_id == self.scope.project_id,
                        Source.canonical_url == canonical,
                        Source.fetched_at > now - timedelta(seconds=self.cache_seconds),
                    )
                    .order_by(Source.fetched_at.desc())
                    .limit(1)
                )
                if source is None:
                    snapshot = await self.fetcher.fetch(canonical)
                    source = Source(
                        project_id=self.scope.project_id,
                        canonical_url=canonical,
                        final_url=snapshot.final_url,
                        title=snapshot.title,
                        content_hash=hashlib.sha256(snapshot.text.encode()).hexdigest(),
                        snapshot=snapshot.text,
                        fetched_at=now,
                    )
                    session.add(source)
                    await session.flush()
                evidence = Evidence(
                    project_id=self.scope.project_id,
                    run_id=self.scope.run_id,
                    source_id=source.id,
                    excerpt=source.snapshot[:1200],
                    locator=f"characters 0:{min(1200, len(source.snapshot))}",
                    relevance=0,
                    retrieved_at=source.fetched_at,
                )
                session.add(evidence)
                await session.flush()
            self.fetcher.policy.canonical(source.final_url)
            return (
                EvidenceRef(
                    id=evidence.id,
                    source_id=source.id,
                    excerpt=evidence.excerpt,
                    locator=evidence.locator,
                    retrieved_at=evidence.retrieved_at,
                    relevance=evidence.relevance,
                ),
                SourceReference(id=source.id, title=source.title, url=source.final_url),
            )

    async def collect(
        self,
        requests: tuple[ToolRequest, ...],
        *,
        research_round: int,
    ) -> EvidenceBatch:
        await self._authorize()
        if len(requests) > 8 or not 0 <= research_round <= 3:
            raise ValueError("Research dispatch exceeds tool limits")
        evidence: dict[UUID, EvidenceRef] = {}
        references: dict[UUID, SourceReference] = {}
        errors: list[ResearchError] = []
        for request in requests:
            urls: tuple[str, ...]
            failure: ResearchFailure | None = None
            try:
                if isinstance(request, FetchRequest):
                    urls = (str(request.url),)
                elif isinstance(request, DiscoveryRequest):
                    urls = self._curated(request.query)
                    try:
                        urls = await self.discover(request.query)
                    except ResearchFailure as exc:
                        failure = exc
                else:
                    # Local document retrieval belongs to the next implementation phase.
                    continue
                for url in urls:
                    try:
                        item, reference = await self._source(url)
                        evidence[item.id], references[reference.id] = item, reference
                    except ResearchFailure as exc:
                        failure = exc
                if failure is not None:
                    raise failure
            except ResearchFailure as exc:
                errors.append(
                    ResearchError(request_id=request.id, category=exc.category, message=str(exc))
                )
        return EvidenceBatch(
            evidence=tuple(evidence.values()),
            references=tuple(references.values()),
            errors=tuple(errors),
        )

    async def snapshots(self, source_ids: tuple[UUID, ...]) -> Mapping[UUID, str]:
        await self._authorize()
        if len(source_ids) > 32:
            raise ValueError("Too many source snapshots")
        async with self.database.sessions() as session:
            rows = await session.execute(
                select(Source.id, Source.snapshot)
                .join(Evidence, Evidence.source_id == Source.id)
                .where(
                    Source.id.in_(source_ids),
                    Source.project_id == self.scope.project_id,
                    Evidence.project_id == self.scope.project_id,
                    Evidence.run_id == self.scope.run_id,
                )
            )
            result = {identity: snapshot for identity, snapshot in rows.all()}
        if set(result) != set(source_ids):
            raise PermissionError("Source is outside this research run")
        return result
