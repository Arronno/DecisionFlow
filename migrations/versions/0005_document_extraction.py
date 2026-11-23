"""Immutable extracted snapshots and explicit document revision chains."""

from alembic import op

revision = "0005_document_extraction"
down_revision = "0004_document_staging"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""ALTER TABLE documents
        ADD COLUMN version integer NOT NULL DEFAULT 1,
        ADD COLUMN previous_document_id uuid,
        ADD CONSTRAINT document_previous_scope FOREIGN KEY(previous_document_id, project_id)
            REFERENCES documents(id, project_id),
        ADD CONSTRAINT document_next_version UNIQUE(previous_document_id),
        ADD CONSTRAINT document_version CHECK((version = 1 AND previous_document_id IS NULL)
            OR (version > 1 AND previous_document_id IS NOT NULL))""")
    op.execute("ALTER TABLE documents DROP CONSTRAINT document_status")
    op.execute("""ALTER TABLE documents ADD CONSTRAINT document_status CHECK(
        status IN ('queued','staged','extracted','failed'))""")
    op.execute("""CREATE TABLE document_snapshots (
        id uuid PRIMARY KEY, created_at timestamptz NOT NULL DEFAULT now(),
        document_id uuid NOT NULL UNIQUE, project_id uuid NOT NULL REFERENCES projects(id),
        extractor_version varchar(40) NOT NULL, text text NOT NULL,
        text_hash varchar(64) NOT NULL, segments jsonb NOT NULL, page_count integer,
        FOREIGN KEY(document_id, project_id) REFERENCES documents(id, project_id),
        CONSTRAINT snapshot_text_size CHECK(length(text) BETWEEN 1 AND 1000000),
        CONSTRAINT snapshot_pages CHECK(page_count IS NULL OR page_count BETWEEN 1 AND 200))""")
    op.execute("CREATE INDEX ix_document_snapshots_project_id ON document_snapshots(project_id)")
    op.execute("""CREATE TRIGGER immutable_document_snapshots BEFORE UPDATE ON document_snapshots
        FOR EACH ROW EXECUTE FUNCTION protect_research_snapshot()""")


def downgrade() -> None:
    op.execute("DROP TABLE document_snapshots")
    op.execute("UPDATE documents SET status='staged' WHERE status='extracted'")
    op.execute("ALTER TABLE documents DROP CONSTRAINT document_status")
    op.execute("""ALTER TABLE documents ADD CONSTRAINT document_status
        CHECK(status IN ('queued','staged','failed'))""")
    op.execute("ALTER TABLE documents DROP COLUMN previous_document_id, DROP COLUMN version")
