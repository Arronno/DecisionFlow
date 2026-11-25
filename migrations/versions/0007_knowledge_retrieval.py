"""Document-backed citations and replay-stable knowledge collection."""

from alembic import op

revision = "0007_knowledge_retrieval"
down_revision = "0006_document_vectors"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE document_chunks ADD CONSTRAINT chunk_scope UNIQUE(id, project_id)")
    op.execute("""ALTER TABLE sources ALTER COLUMN canonical_url DROP NOT NULL,
        ALTER COLUMN final_url DROP NOT NULL, ALTER COLUMN snapshot DROP NOT NULL,
        ADD COLUMN document_id uuid, ADD COLUMN document_snapshot_id uuid,
        ADD CONSTRAINT source_snapshot_scope
        FOREIGN KEY(document_snapshot_id, document_id, project_id)
            REFERENCES document_snapshots(id, document_id, project_id),
        ADD CONSTRAINT source_document_snapshot UNIQUE(project_id, document_snapshot_id)""")
    op.execute("ALTER TABLE sources DROP CONSTRAINT source_size")
    op.execute("""ALTER TABLE sources ADD CONSTRAINT source_size
        CHECK(snapshot IS NULL OR length(snapshot) BETWEEN 1 AND 100000),
        ADD CONSTRAINT source_location CHECK(
            (document_snapshot_id IS NULL AND document_id IS NULL AND canonical_url IS NOT NULL
                AND final_url IS NOT NULL AND snapshot IS NOT NULL)
            OR (document_snapshot_id IS NOT NULL AND document_id IS NOT NULL
                AND canonical_url IS NULL AND final_url IS NULL AND snapshot IS NULL))""")
    op.execute("""ALTER TABLE evidence ADD COLUMN chunk_id uuid,
        ADD CONSTRAINT evidence_chunk_scope FOREIGN KEY(chunk_id, project_id)
            REFERENCES document_chunks(id, project_id), DROP CONSTRAINT evidence_replay,
        ADD CONSTRAINT evidence_replay UNIQUE(run_id, source_id, locator)""")
    op.execute("""CREATE TABLE knowledge_collections (
        id uuid PRIMARY KEY, created_at timestamptz NOT NULL DEFAULT now(),
        project_id uuid NOT NULL REFERENCES projects(id), run_id uuid NOT NULL,
        request_id uuid NOT NULL, query varchar(200) NOT NULL, payload jsonb NOT NULL,
        FOREIGN KEY(run_id, project_id) REFERENCES runs(id, project_id),
        CONSTRAINT knowledge_request_replay UNIQUE(run_id, request_id))""")
    op.execute(
        "CREATE INDEX ix_knowledge_collections_project_id ON knowledge_collections(project_id)"
    )
    op.execute("""CREATE TRIGGER immutable_knowledge_collections
        BEFORE UPDATE ON knowledge_collections
        FOR EACH ROW EXECUTE FUNCTION protect_research_snapshot()""")


def downgrade() -> None:
    # Application data is not discarded implicitly: old schema cannot represent these citations.
    op.execute("""DO $$ BEGIN
        IF EXISTS(SELECT 1 FROM sources WHERE document_snapshot_id IS NOT NULL) THEN
            RAISE EXCEPTION 'Document citations require explicit export/removal before downgrade';
        END IF; END $$""")
    op.execute("DROP TABLE knowledge_collections")
    op.execute("ALTER TABLE evidence DROP COLUMN chunk_id, DROP CONSTRAINT evidence_replay")
    op.execute("ALTER TABLE evidence ADD CONSTRAINT evidence_replay UNIQUE(run_id, source_id)")
    op.execute("ALTER TABLE sources DROP CONSTRAINT source_location")
    op.execute("""ALTER TABLE sources DROP COLUMN document_snapshot_id, DROP COLUMN document_id,
        ALTER COLUMN canonical_url SET NOT NULL, ALTER COLUMN final_url SET NOT NULL,
        ALTER COLUMN snapshot SET NOT NULL, DROP CONSTRAINT source_size""")
    op.execute("""ALTER TABLE sources ADD CONSTRAINT source_size
        CHECK(length(snapshot) BETWEEN 1 AND 100000)""")
    op.execute("ALTER TABLE document_chunks DROP CONSTRAINT chunk_scope")
