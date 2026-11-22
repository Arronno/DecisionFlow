"""Scoped documents and durable staging-validation jobs."""

from alembic import op

revision = "0004_document_staging"
down_revision = "0003_research_sources"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""CREATE TABLE documents (
        id uuid PRIMARY KEY, created_at timestamptz NOT NULL DEFAULT now(),
        project_id uuid NOT NULL REFERENCES projects(id), filename varchar(200) NOT NULL,
        media_type varchar(100) NOT NULL, content_hash varchar(64) NOT NULL,
        size_bytes integer NOT NULL, idempotency_key varchar(120) NOT NULL,
        status varchar(20) NOT NULL DEFAULT 'queued', error_category varchar(50),
        validated_at timestamptz,
        CONSTRAINT document_scope UNIQUE(id, project_id),
        CONSTRAINT document_idempotency UNIQUE(project_id, idempotency_key),
        CONSTRAINT document_size CHECK(size_bytes BETWEEN 1 AND 10485760),
        CONSTRAINT document_status CHECK(status IN ('queued','staged','failed')))""")
    op.execute("CREATE INDEX ix_documents_project_id ON documents(project_id)")
    op.execute("""ALTER TABLE jobs ADD COLUMN document_id uuid,
        ADD CONSTRAINT job_document_fk FOREIGN KEY(document_id, project_id)
            REFERENCES documents(id, project_id),
        ADD CONSTRAINT job_document_kind CHECK(document_id IS NULL OR
            (kind = 'ingestion' AND run_id IS NULL))""")
    op.execute("CREATE INDEX ix_jobs_document_id ON jobs(document_id)")


def downgrade() -> None:
    op.execute("ALTER TABLE jobs DROP COLUMN document_id")
    op.execute("DROP TABLE documents")
