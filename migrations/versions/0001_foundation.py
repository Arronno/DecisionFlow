"""Initial application schema; LangGraph owns checkpoint tables separately."""

from alembic import op

revision = "0001_foundation"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
CREATE EXTENSION IF NOT EXISTS vector
""")
    op.execute("""
CREATE SCHEMA IF NOT EXISTS checkpoints
""")
    op.execute("""
CREATE TABLE projects (
    name VARCHAR(200) NOT NULL,
    description TEXT DEFAULT '' NOT NULL,
    id UUID NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT project_name_not_blank CHECK (length(trim(name)) > 0)
)
""")
    op.execute("""
CREATE TABLE quota_windows (
    provider_label VARCHAR(100) NOT NULL,
    window_start TIMESTAMP WITH TIME ZONE NOT NULL,
    reserved_requests INTEGER DEFAULT '0' NOT NULL,
    reserved_tokens INTEGER DEFAULT '0' NOT NULL,
    PRIMARY KEY (provider_label, window_start),
    CONSTRAINT quota_positive CHECK (reserved_requests >= 0 AND reserved_tokens >= 0)
)
""")
    op.execute("""
CREATE TABLE threads (
    project_id UUID NOT NULL,
    title VARCHAR(200) NOT NULL,
    id UUID NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT thread_scope UNIQUE (id, project_id),
    CONSTRAINT thread_title_not_blank CHECK (length(trim(title)) > 0),
    FOREIGN KEY(project_id) REFERENCES projects (id)
)
""")
    op.execute("""
CREATE INDEX ix_threads_project_id ON threads (project_id)
""")
    op.execute("""
CREATE TABLE runs (
    project_id UUID NOT NULL,
    thread_id UUID NOT NULL,
    question TEXT NOT NULL,
    status VARCHAR(30) DEFAULT 'queued' NOT NULL,
    effective_config JSONB DEFAULT '{}' NOT NULL,
    id UUID NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    PRIMARY KEY (id),
    FOREIGN KEY(thread_id, project_id) REFERENCES threads (id, project_id),
    CONSTRAINT run_scope UNIQUE (id, project_id),
    CONSTRAINT run_status CHECK (status IN
('queued','running','awaiting_review','paused_quota','approved','rejected','failed','cancelled')),
    FOREIGN KEY(project_id) REFERENCES projects (id)
)
""")
    op.execute("""
CREATE INDEX ix_runs_project_id ON runs (project_id)
""")
    op.execute("""
CREATE INDEX ix_runs_thread_id ON runs (thread_id)
""")
    op.execute("""
CREATE UNIQUE INDEX one_active_run_per_thread ON runs (thread_id) WHERE status IN
('queued','running','awaiting_review','paused_quota')
""")
    op.execute("""
CREATE TABLE jobs (
    project_id UUID NOT NULL,
    run_id UUID,
    kind VARCHAR(30) NOT NULL,
    dedup_key VARCHAR(200) NOT NULL,
    status VARCHAR(20) DEFAULT 'queued' NOT NULL,
    attempts INTEGER DEFAULT '0' NOT NULL,
    max_attempts INTEGER DEFAULT '3' NOT NULL,
    available_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    lease_owner VARCHAR(100),
    lease_token UUID,
    lease_expires_at TIMESTAMP WITH TIME ZONE,
    last_error VARCHAR(100),
    id UUID NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    PRIMARY KEY (id),
    FOREIGN KEY(run_id, project_id) REFERENCES runs (id, project_id),
    CONSTRAINT job_dedup UNIQUE (project_id, dedup_key),
    CONSTRAINT job_kind CHECK (kind IN ('diagnostic','run','ingestion')),
    CONSTRAINT job_status CHECK (status IN ('queued','running','succeeded','failed')),
    CONSTRAINT job_attempts CHECK (attempts >= 0 AND max_attempts BETWEEN 1 AND 10),
    CONSTRAINT job_lease CHECK ((status = 'running' AND lease_owner IS NOT NULL AND
lease_token IS NOT NULL AND lease_expires_at IS NOT NULL) OR (status <> 'running' AND
lease_owner IS NULL AND lease_token IS NULL AND lease_expires_at IS NULL)),
    FOREIGN KEY(project_id) REFERENCES projects (id)
)
""")
    op.execute("""
CREATE INDEX ix_jobs_project_id ON jobs (project_id)
""")
    op.execute("""
CREATE INDEX job_claim ON jobs (status, available_at, lease_expires_at)
""")
    op.execute("""
CREATE TABLE llm_attempts (
    run_id UUID NOT NULL,
    node VARCHAR(100) NOT NULL,
    attempt INTEGER NOT NULL,
    model VARCHAR(100) NOT NULL,
    outcome VARCHAR(20) DEFAULT 'reserved' NOT NULL,
    reserved_input_tokens INTEGER NOT NULL,
    reserved_output_tokens INTEGER NOT NULL,
    actual_input_tokens INTEGER,
    actual_output_tokens INTEGER,
    latency_ms INTEGER,
    id UUID NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT llm_attempt_identity UNIQUE (run_id, node, attempt),
    CONSTRAINT llm_attempt_positive CHECK (attempt > 0),
    CONSTRAINT llm_usage_positive CHECK (reserved_input_tokens >= 0 AND
reserved_output_tokens >= 0 AND (actual_input_tokens IS NULL OR actual_input_tokens >=
0) AND (actual_output_tokens IS NULL OR actual_output_tokens >= 0) AND (latency_ms IS
NULL OR latency_ms >= 0)),
    CONSTRAINT llm_outcome CHECK (outcome IN
('reserved','succeeded','failed','ambiguous')),
    FOREIGN KEY(run_id) REFERENCES runs (id)
)
""")
    op.execute("""
CREATE INDEX ix_llm_attempts_run_id ON llm_attempts (run_id)
""")
    op.execute("""
CREATE TABLE run_events (
    run_id UUID NOT NULL,
    sequence INTEGER NOT NULL,
    event_type VARCHAR(100) NOT NULL,
    details JSONB DEFAULT '{}' NOT NULL,
    id UUID NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT run_event_sequence UNIQUE (run_id, sequence),
    FOREIGN KEY(run_id) REFERENCES runs (id)
)
""")
    op.execute("""
CREATE INDEX ix_run_events_run_id ON run_events (run_id)
""")


def downgrade() -> None:
    op.execute("""
DROP TABLE run_events
""")
    op.execute("""
DROP TABLE llm_attempts
""")
    op.execute("""
DROP TABLE jobs
""")
    op.execute("""
DROP TABLE runs
""")
    op.execute("""
DROP TABLE threads
""")
    op.execute("""
DROP TABLE quota_windows
""")
    op.execute("""
DROP TABLE projects
""")
    # Preserve the vector extension and LangGraph schema/history.
