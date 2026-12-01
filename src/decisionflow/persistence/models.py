"""Application-owned tables. Checkpoint tables belong to LangGraph."""

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from pgvector.sqlalchemy import VECTOR
from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Identity:
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Project(Identity, Base):
    __tablename__ = "projects"
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="", server_default="")
    __table_args__ = (CheckConstraint("length(trim(name)) > 0", name="project_name_not_blank"),)


class Thread(Identity, Base):
    __tablename__ = "threads"
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"), index=True)
    title: Mapped[str] = mapped_column(String(200))
    __table_args__ = (
        UniqueConstraint("id", "project_id", name="thread_scope"),
        CheckConstraint("length(trim(title)) > 0", name="thread_title_not_blank"),
    )


class Run(Identity, Base):
    __tablename__ = "runs"
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"), index=True)
    thread_id: Mapped[UUID] = mapped_column(index=True)
    question: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(30), default="queued", server_default="queued")
    effective_config: Mapped[dict[str, Any]] = mapped_column(
        JSONB, default=dict, server_default="{}"
    )
    idempotency_key: Mapped[str | None] = mapped_column(String(200))
    result: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    stop_reason: Mapped[str | None] = mapped_column(String(50))
    active_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    remaining_seconds: Mapped[float] = mapped_column(Float, default=600, server_default="600")
    node_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    resume_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    event_sequence: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    __table_args__ = (
        UniqueConstraint("project_id", "idempotency_key", name="run_idempotency"),
        ForeignKeyConstraint(["thread_id", "project_id"], ["threads.id", "threads.project_id"]),
        UniqueConstraint("id", "project_id", name="run_scope"),
        UniqueConstraint("id", "thread_id", "project_id", name="run_thread_scope"),
        CheckConstraint(
            "status IN ('queued','running','awaiting_review','paused_quota',"
            "'approved','rejected','failed','cancelled','succeeded')",
            name="run_status",
        ),
        Index(
            "one_active_run_per_thread",
            "thread_id",
            unique=True,
            postgresql_where=text(
                "status IN ('queued','running','awaiting_review','paused_quota')"
            ),
        ),
    )


class ReportRevision(Base):
    __tablename__ = "report_revisions"
    run_id: Mapped[UUID] = mapped_column(primary_key=True)
    project_id: Mapped[UUID] = mapped_column(primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, primary_key=True)
    report: Mapped[dict[str, Any]] = mapped_column(JSONB)
    __table_args__ = (
        ForeignKeyConstraint(["run_id", "project_id"], ["runs.id", "runs.project_id"]),
        CheckConstraint("revision > 0", name="report_revision_positive"),
    )


class ReportReview(Identity, Base):
    __tablename__ = "report_reviews"
    project_id: Mapped[UUID]
    run_id: Mapped[UUID]
    revision: Mapped[int] = mapped_column(Integer)
    decision: Mapped[str] = mapped_column(String(10))
    feedback: Mapped[str] = mapped_column(String(1000))
    idempotency_key: Mapped[str] = mapped_column(String(120))
    __table_args__ = (
        UniqueConstraint("id", "run_id", "project_id", "revision", name="review_ticket_scope"),
        ForeignKeyConstraint(["run_id", "project_id"], ["runs.id", "runs.project_id"]),
        ForeignKeyConstraint(
            ["run_id", "project_id", "revision"],
            ["report_revisions.run_id", "report_revisions.project_id", "report_revisions.revision"],
        ),
        UniqueConstraint("run_id", "revision", name="one_report_review_per_revision"),
        UniqueConstraint("run_id", "idempotency_key", name="report_review_idempotency"),
        CheckConstraint("revision > 0", name="report_review_revision"),
        CheckConstraint("decision IN ('approve','reject','revise')", name="report_review_decision"),
        CheckConstraint(
            "decision <> 'revise' OR trim(feedback) <> ''", name="report_review_feedback"
        ),
    )


class Job(Identity, Base):
    __tablename__ = "jobs"
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"), index=True)
    run_id: Mapped[UUID | None] = mapped_column(nullable=True)
    document_id: Mapped[UUID | None] = mapped_column(nullable=True, index=True)
    index_id: Mapped[UUID | None] = mapped_column(nullable=True, index=True)
    kind: Mapped[str] = mapped_column(String(30))
    dedup_key: Mapped[str] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(20), default="queued", server_default="queued")
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    max_attempts: Mapped[int] = mapped_column(Integer, default=3, server_default="3")
    available_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    lease_owner: Mapped[str | None] = mapped_column(String(100))
    lease_token: Mapped[UUID | None]
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(String(100))
    __table_args__ = (
        ForeignKeyConstraint(["run_id", "project_id"], ["runs.id", "runs.project_id"]),
        ForeignKeyConstraint(
            ["document_id", "project_id"], ["documents.id", "documents.project_id"]
        ),
        CheckConstraint(
            "document_id IS NULL OR (kind IN ('ingestion','indexing') AND run_id IS NULL)",
            name="job_document_kind",
        ),
        ForeignKeyConstraint(
            ["index_id", "project_id", "document_id"],
            ["document_indexes.id", "document_indexes.project_id", "document_indexes.document_id"],
        ),
        CheckConstraint(
            "(kind = 'indexing' AND index_id IS NOT NULL AND document_id IS NOT NULL) OR "
            "(kind <> 'indexing' AND index_id IS NULL)",
            name="job_index_kind",
        ),
        UniqueConstraint("project_id", "dedup_key", name="job_dedup"),
        CheckConstraint(
            "kind IN ('diagnostic','run','ingestion','indexing','review')", name="job_kind"
        ),
        CheckConstraint("status IN ('queued','running','succeeded','failed')", name="job_status"),
        CheckConstraint("attempts >= 0 AND max_attempts BETWEEN 1 AND 10", name="job_attempts"),
        CheckConstraint(
            "(status = 'running' AND lease_owner IS NOT NULL AND lease_token IS NOT NULL "
            "AND lease_expires_at IS NOT NULL) OR (status <> 'running' AND lease_owner IS NULL "
            "AND lease_token IS NULL AND lease_expires_at IS NULL)",
            name="job_lease",
        ),
        Index("job_claim", "status", "available_at", "lease_expires_at"),
    )


class RunEvent(Identity, Base):
    __tablename__ = "run_events"
    run_id: Mapped[UUID] = mapped_column(ForeignKey("runs.id"), index=True)
    sequence: Mapped[int] = mapped_column(Integer)
    event_type: Mapped[str] = mapped_column(String(100))
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    __table_args__ = (UniqueConstraint("run_id", "sequence", name="run_event_sequence"),)


class LLMAttempt(Identity, Base):
    __tablename__ = "llm_attempts"
    run_id: Mapped[UUID] = mapped_column(ForeignKey("runs.id"), index=True)
    node: Mapped[str] = mapped_column(String(100))
    attempt: Mapped[int] = mapped_column(Integer)
    model: Mapped[str] = mapped_column(String(100))
    outcome: Mapped[str] = mapped_column(String(20), default="reserved", server_default="reserved")
    reserved_input_tokens: Mapped[int] = mapped_column(Integer)
    reserved_output_tokens: Mapped[int] = mapped_column(Integer)
    actual_input_tokens: Mapped[int | None] = mapped_column(Integer)
    actual_output_tokens: Mapped[int | None] = mapped_column(Integer)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    provider_label: Mapped[str] = mapped_column(
        String(100), default="mock", server_default="mock", index=True
    )
    error_category: Mapped[str | None] = mapped_column(String(50))
    usage_details: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        UniqueConstraint("run_id", "node", "attempt", name="llm_attempt_identity"),
        CheckConstraint("attempt > 0", name="llm_attempt_positive"),
        CheckConstraint(
            "reserved_input_tokens >= 0 AND reserved_output_tokens >= 0 "
            "AND (actual_input_tokens IS NULL OR actual_input_tokens >= 0) "
            "AND (actual_output_tokens IS NULL OR actual_output_tokens >= 0) "
            "AND (latency_ms IS NULL OR latency_ms >= 0)",
            name="llm_usage_positive",
        ),
        CheckConstraint(
            "outcome IN ('reserved','succeeded','failed','ambiguous')", name="llm_outcome"
        ),
    )


class QuotaWindow(Base):
    __tablename__ = "quota_windows"
    provider_label: Mapped[str] = mapped_column(String(100), primary_key=True)
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    reserved_requests: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    reserved_tokens: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    __table_args__ = (
        CheckConstraint("reserved_requests >= 0 AND reserved_tokens >= 0", name="quota_positive"),
    )


class ProviderGate(Base):
    __tablename__ = "provider_gates"
    label: Mapped[str] = mapped_column(String(100), primary_key=True)
    active_attempt: Mapped[UUID | None]
    active_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cooldown_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Source(Identity, Base):
    """Append-only extracted source versions; cache hits never rewrite snapshots."""

    __tablename__ = "sources"
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"), index=True)
    canonical_url: Mapped[str | None] = mapped_column(String(2048))
    final_url: Mapped[str | None] = mapped_column(String(2048))
    title: Mapped[str] = mapped_column(String(200))
    content_hash: Mapped[str] = mapped_column(String(64))
    snapshot: Mapped[str | None] = mapped_column(Text)
    document_id: Mapped[UUID | None]
    document_snapshot_id: Mapped[UUID | None]
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        UniqueConstraint("id", "project_id", name="source_scope"),
        CheckConstraint(
            "snapshot IS NULL OR length(snapshot) BETWEEN 1 AND 100000", name="source_size"
        ),
        ForeignKeyConstraint(
            ["document_snapshot_id", "document_id", "project_id"],
            [
                "document_snapshots.id",
                "document_snapshots.document_id",
                "document_snapshots.project_id",
            ],
        ),
        UniqueConstraint("project_id", "document_snapshot_id", name="source_document_snapshot"),
        CheckConstraint(
            "(document_snapshot_id IS NULL AND document_id IS NULL AND "
            "canonical_url IS NOT NULL AND final_url IS NOT NULL AND snapshot IS NOT NULL) OR "
            "(document_snapshot_id IS NOT NULL AND document_id IS NOT NULL "
            "AND canonical_url IS NULL "
            "AND final_url IS NULL AND snapshot IS NULL)",
            name="source_location",
        ),
        Index("source_cache", "project_id", "canonical_url", "fetched_at"),
    )


class Evidence(Identity, Base):
    __tablename__ = "evidence"
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"), index=True)
    run_id: Mapped[UUID] = mapped_column(index=True)
    source_id: Mapped[UUID] = mapped_column(index=True)
    chunk_id: Mapped[UUID | None]
    excerpt: Mapped[str] = mapped_column(Text)
    locator: Mapped[str] = mapped_column(String(200))
    relevance: Mapped[float] = mapped_column(Float)
    retrieved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        ForeignKeyConstraint(["run_id", "project_id"], ["runs.id", "runs.project_id"]),
        ForeignKeyConstraint(["source_id", "project_id"], ["sources.id", "sources.project_id"]),
        UniqueConstraint("run_id", "source_id", "locator", name="evidence_replay"),
        ForeignKeyConstraint(
            ["chunk_id", "project_id"], ["document_chunks.id", "document_chunks.project_id"]
        ),
        CheckConstraint("length(excerpt) BETWEEN 1 AND 1200", name="evidence_size"),
        CheckConstraint("relevance BETWEEN 0 AND 1", name="evidence_relevance"),
    )


class Document(Identity, Base):
    __tablename__ = "documents"
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"), index=True)
    filename: Mapped[str] = mapped_column(String(200))
    media_type: Mapped[str] = mapped_column(String(100))
    content_hash: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int] = mapped_column(Integer)
    idempotency_key: Mapped[str] = mapped_column(String(120))
    status: Mapped[str] = mapped_column(String(20), default="queued", server_default="queued")
    error_category: Mapped[str | None] = mapped_column(String(50))
    validated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    previous_document_id: Mapped[UUID | None]

    __table_args__ = (
        UniqueConstraint("id", "project_id", name="document_scope"),
        UniqueConstraint("project_id", "idempotency_key", name="document_idempotency"),
        CheckConstraint("size_bytes BETWEEN 1 AND 10485760", name="document_size"),
        CheckConstraint(
            "status IN ('queued','staged','extracted','failed')", name="document_status"
        ),
        ForeignKeyConstraint(
            ["previous_document_id", "project_id"], ["documents.id", "documents.project_id"]
        ),
        UniqueConstraint("previous_document_id", name="document_next_version"),
        CheckConstraint(
            "(version = 1 AND previous_document_id IS NULL) OR "
            "(version > 1 AND previous_document_id IS NOT NULL)",
            name="document_version",
        ),
    )


class DocumentSnapshot(Identity, Base):
    __tablename__ = "document_snapshots"
    document_id: Mapped[UUID] = mapped_column(unique=True)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"), index=True)
    extractor_version: Mapped[str] = mapped_column(String(40))
    text: Mapped[str] = mapped_column(Text)
    text_hash: Mapped[str] = mapped_column(String(64))
    segments: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    page_count: Mapped[int | None] = mapped_column(Integer)
    __table_args__ = (
        UniqueConstraint("id", "document_id", "project_id", name="snapshot_scope"),
        ForeignKeyConstraint(
            ["document_id", "project_id"], ["documents.id", "documents.project_id"]
        ),
        CheckConstraint("length(text) BETWEEN 1 AND 1000000", name="snapshot_text_size"),
        CheckConstraint(
            "page_count IS NULL OR page_count BETWEEN 1 AND 200", name="snapshot_pages"
        ),
    )


class DocumentIndex(Identity, Base):
    __tablename__ = "document_indexes"
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"), index=True)
    document_id: Mapped[UUID]
    snapshot_id: Mapped[UUID]
    model_fingerprint: Mapped[str] = mapped_column(String(64))
    model_name: Mapped[str] = mapped_column(String(100))
    model_revision: Mapped[str] = mapped_column(String(40))
    dimensions: Mapped[int] = mapped_column(Integer, default=384, server_default="384")
    chunk_tokens: Mapped[int] = mapped_column(Integer)
    chunk_overlap: Mapped[int] = mapped_column(Integer)
    chunk_algorithm: Mapped[str] = mapped_column(
        String(40), default="wp-offset-v1", server_default="wp-offset-v1"
    )
    status: Mapped[str] = mapped_column(String(20), default="queued", server_default="queued")
    error_category: Mapped[str | None] = mapped_column(String(50))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    config: Mapped[dict[str, Any]] = mapped_column(JSONB)
    retry_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    __table_args__ = (
        ForeignKeyConstraint(
            ["snapshot_id", "document_id", "project_id"],
            [
                "document_snapshots.id",
                "document_snapshots.document_id",
                "document_snapshots.project_id",
            ],
        ),
        UniqueConstraint("id", "project_id", "document_id", name="index_document_scope"),
        UniqueConstraint("id", "project_id", "model_fingerprint", name="index_model_scope"),
        UniqueConstraint(
            "project_id",
            "snapshot_id",
            "model_fingerprint",
            "chunk_tokens",
            "chunk_overlap",
            "chunk_algorithm",
            name="index_replay",
        ),
        CheckConstraint("status IN ('queued','ready','failed')", name="index_status"),
        CheckConstraint("retry_count BETWEEN 0 AND 2", name="index_retries"),
        CheckConstraint(
            "dimensions = 384 AND chunk_tokens BETWEEN 180 AND 220 "
            "AND chunk_overlap BETWEEN 0 AND 100",
            name="index_config",
        ),
    )


class EmbeddingCache(Identity, Base):
    __tablename__ = "embedding_cache"
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"), index=True)
    model_fingerprint: Mapped[str] = mapped_column(String(64))
    text_hash: Mapped[str] = mapped_column(String(64))
    embedding: Mapped[list[float]] = mapped_column(VECTOR(384))
    __table_args__ = (
        UniqueConstraint("project_id", "model_fingerprint", "text_hash", name="embedding_replay"),
        UniqueConstraint("id", "project_id", "model_fingerprint", name="embedding_scope"),
        CheckConstraint(
            "vector_norm(embedding) BETWEEN 0.999 AND 1.001", name="embedding_normalized"
        ),
    )


class DocumentChunk(Identity, Base):
    __tablename__ = "document_chunks"
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"), index=True)
    index_id: Mapped[UUID] = mapped_column(index=True)
    model_fingerprint: Mapped[str] = mapped_column(String(64))
    embedding_id: Mapped[UUID]
    position: Mapped[int] = mapped_column(Integer)
    start_offset: Mapped[int] = mapped_column(Integer)
    end_offset: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    token_count: Mapped[int] = mapped_column(Integer)
    page: Mapped[int | None] = mapped_column(Integer)
    heading: Mapped[str | None] = mapped_column(String(200))
    __table_args__ = (
        UniqueConstraint("id", "project_id", name="chunk_scope"),
        ForeignKeyConstraint(
            ["index_id", "project_id", "model_fingerprint"],
            [
                "document_indexes.id",
                "document_indexes.project_id",
                "document_indexes.model_fingerprint",
            ],
        ),
        ForeignKeyConstraint(
            ["embedding_id", "project_id", "model_fingerprint"],
            [
                "embedding_cache.id",
                "embedding_cache.project_id",
                "embedding_cache.model_fingerprint",
            ],
        ),
        UniqueConstraint("index_id", "position", name="chunk_replay"),
        CheckConstraint(
            "position >= 0 AND start_offset >= 0 AND end_offset > start_offset AND "
            "length(text) BETWEEN 1 AND 12000 AND token_count BETWEEN 1 AND 220",
            name="chunk_bounds",
        ),
        CheckConstraint("page IS NULL OR page BETWEEN 1 AND 200", name="chunk_page"),
    )


class KnowledgeCollection(Identity, Base):
    __tablename__ = "knowledge_collections"
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"), index=True)
    run_id: Mapped[UUID]
    request_id: Mapped[UUID]
    query: Mapped[str] = mapped_column(String(200))
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    __table_args__ = (
        ForeignKeyConstraint(["run_id", "project_id"], ["runs.id", "runs.project_id"]),
        UniqueConstraint("run_id", "request_id", name="knowledge_request_replay"),
    )


class Memory(Identity, Base):
    __tablename__ = "memories"
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"), index=True)
    kind: Mapped[str] = mapped_column(String(30))
    content: Mapped[str] = mapped_column(Text)
    source_report_revision: Mapped[int | None]
    source_run_id: Mapped[UUID | None]
    supersedes_id: Mapped[UUID | None]
    __table_args__ = (
        UniqueConstraint("id", "project_id", name="memory_scope"),
        ForeignKeyConstraint(["source_run_id", "project_id"], ["runs.id", "runs.project_id"]),
        ForeignKeyConstraint(
            ["source_run_id", "project_id", "source_report_revision"],
            ["report_revisions.run_id", "report_revisions.project_id", "report_revisions.revision"],
        ),
        CheckConstraint(
            "source_report_revision IS NULL OR source_run_id IS NOT NULL",
            name="memory_revision_source",
        ),
        ForeignKeyConstraint(
            ["supersedes_id", "project_id"], ["memories.id", "memories.project_id"]
        ),
        CheckConstraint(
            "kind IN ('preference','decision','research_summary','recommendation')",
            name="memory_kind",
        ),
        CheckConstraint("length(trim(content)) BETWEEN 1 AND 1000", name="memory_content"),
        CheckConstraint(
            "(kind = 'preference') = (source_run_id IS NULL)", name="memory_provenance"
        ),
    )


class MemoryDecision(Identity, Base):
    __tablename__ = "memory_decisions"
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"), index=True)
    memory_id: Mapped[UUID] = mapped_column(unique=True)
    decision: Mapped[str] = mapped_column(String(10))
    actor: Mapped[str] = mapped_column(String(100))
    reason: Mapped[str] = mapped_column(String(1000))
    __table_args__ = (
        ForeignKeyConstraint(["memory_id", "project_id"], ["memories.id", "memories.project_id"]),
        CheckConstraint("decision IN ('approved','rejected')", name="memory_decision"),
        CheckConstraint(
            "length(trim(actor)) > 0 AND length(trim(reason)) > 0", name="memory_approval_actor"
        ),
    )


class ConversationTurn(Identity, Base):
    __tablename__ = "conversation_turns"
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"), index=True)
    thread_id: Mapped[UUID]
    run_id: Mapped[UUID] = mapped_column(unique=True)
    sequence: Mapped[int] = mapped_column(Integer)
    user_text: Mapped[str] = mapped_column(Text)
    assistant_text: Mapped[str] = mapped_column(Text)
    __table_args__ = (
        ForeignKeyConstraint(["thread_id", "project_id"], ["threads.id", "threads.project_id"]),
        ForeignKeyConstraint(
            ["run_id", "thread_id", "project_id"],
            ["runs.id", "runs.thread_id", "runs.project_id"],
        ),
        UniqueConstraint("thread_id", "sequence", name="conversation_sequence"),
        CheckConstraint(
            "sequence > 0 AND length(user_text) BETWEEN 1 AND 4000 "
            "AND length(assistant_text) BETWEEN 1 AND 4000",
            name="conversation_size",
        ),
    )


class ConversationSummary(Identity, Base):
    __tablename__ = "conversation_summaries"
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"), index=True)
    thread_id: Mapped[UUID]
    version: Mapped[int] = mapped_column(Integer)
    through_sequence: Mapped[int] = mapped_column(Integer)
    content: Mapped[str] = mapped_column(Text)
    __table_args__ = (
        ForeignKeyConstraint(["thread_id", "project_id"], ["threads.id", "threads.project_id"]),
        UniqueConstraint("thread_id", "version", name="summary_version"),
        UniqueConstraint("thread_id", "through_sequence", name="summary_coverage"),
        CheckConstraint(
            "version > 0 AND through_sequence > 0 AND octet_length(content) BETWEEN 1 AND 2000",
            name="summary_size",
        ),
    )


class LocalTicket(Identity, Base):
    __tablename__ = "local_tickets"
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"), index=True)
    run_id: Mapped[UUID]
    revision: Mapped[int]
    proposal_id: Mapped[UUID]
    review_id: Mapped[UUID]
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    __table_args__ = (
        UniqueConstraint("id", "project_id", name="ticket_scope"),
        UniqueConstraint("run_id", "revision", "proposal_id", name="ticket_proposal"),
        ForeignKeyConstraint(
            ["run_id", "project_id", "revision"],
            ["report_revisions.run_id", "report_revisions.project_id", "report_revisions.revision"],
        ),
        ForeignKeyConstraint(
            ["review_id", "run_id", "project_id", "revision"],
            [
                "report_reviews.id",
                "report_reviews.run_id",
                "report_reviews.project_id",
                "report_reviews.revision",
            ],
        ),
        CheckConstraint(
            "revision > 0 AND octet_length(payload::text) <= 120000", name="ticket_size"
        ),
    )


class TicketOperation(Identity, Base):
    __tablename__ = "ticket_operations"
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"), index=True)
    operation_key: Mapped[str] = mapped_column(String(120))
    ticket_id: Mapped[UUID]
    __table_args__ = (
        ForeignKeyConstraint(
            ["ticket_id", "project_id"], ["local_tickets.id", "local_tickets.project_id"]
        ),
        UniqueConstraint("project_id", "operation_key", name="ticket_operation_key"),
    )
