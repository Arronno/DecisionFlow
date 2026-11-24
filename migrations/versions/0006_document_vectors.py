"""Versioned document indexes, exact chunks and scoped normalized vector cache."""

from alembic import op

revision = "0006_document_vectors"
down_revision = "0005_document_extraction"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""ALTER TABLE document_snapshots ADD CONSTRAINT snapshot_scope
        UNIQUE(id, document_id, project_id)""")
    op.execute("""CREATE TABLE document_indexes (
        id uuid PRIMARY KEY, created_at timestamptz NOT NULL DEFAULT now(),
        project_id uuid NOT NULL REFERENCES projects(id), document_id uuid NOT NULL,
        snapshot_id uuid NOT NULL, model_fingerprint varchar(64) NOT NULL,
        model_name varchar(100) NOT NULL, model_revision varchar(40) NOT NULL,
        dimensions integer NOT NULL DEFAULT 384, chunk_tokens integer NOT NULL,
        chunk_overlap integer NOT NULL, chunk_algorithm varchar(40) NOT NULL DEFAULT 'wp-offset-v1',
        status varchar(20) NOT NULL DEFAULT 'queued', error_category varchar(50),
        completed_at timestamptz, config jsonb NOT NULL, retry_count integer NOT NULL DEFAULT 0,
        CONSTRAINT index_retries CHECK(retry_count BETWEEN 0 AND 2),
        FOREIGN KEY(snapshot_id, document_id, project_id) REFERENCES document_snapshots(id,
        document_id, project_id),
        CONSTRAINT index_document_scope UNIQUE(id, project_id, document_id),
        CONSTRAINT index_model_scope UNIQUE(id, project_id, model_fingerprint),
        CONSTRAINT index_replay UNIQUE(project_id, snapshot_id, model_fingerprint,
        chunk_tokens, chunk_overlap, chunk_algorithm),
        CONSTRAINT index_status CHECK(status IN ('queued','ready','failed')),
        CONSTRAINT index_config CHECK(dimensions = 384 AND chunk_tokens BETWEEN 180 AND 220 AND
        chunk_overlap BETWEEN 0 AND 100))""")
    op.execute("CREATE INDEX ix_document_indexes_project_id ON document_indexes(project_id)")
    op.execute("""CREATE TABLE embedding_cache (
        id uuid PRIMARY KEY, created_at timestamptz NOT NULL DEFAULT now(),
        project_id uuid NOT NULL REFERENCES projects(id), model_fingerprint varchar(64) NOT NULL,
        text_hash varchar(64) NOT NULL, embedding vector(384) NOT NULL,
        CONSTRAINT embedding_replay UNIQUE(project_id, model_fingerprint, text_hash),
        CONSTRAINT embedding_scope UNIQUE(id, project_id, model_fingerprint),
        CONSTRAINT embedding_normalized CHECK(vector_norm(embedding) BETWEEN 0.999 AND 1.001))""")
    op.execute("CREATE INDEX ix_embedding_cache_project_id ON embedding_cache(project_id)")
    op.execute("""CREATE TABLE document_chunks (
        id uuid PRIMARY KEY, created_at timestamptz NOT NULL DEFAULT now(),
        project_id uuid NOT NULL REFERENCES projects(id), index_id uuid NOT NULL,
        model_fingerprint varchar(64) NOT NULL, embedding_id uuid NOT NULL, position integer
        NOT NULL,
        start_offset integer NOT NULL, end_offset integer NOT NULL, text text NOT NULL,
        token_count integer NOT NULL, page integer, heading varchar(200),
        FOREIGN KEY(index_id, project_id, model_fingerprint) REFERENCES document_indexes(id,
        project_id, model_fingerprint),
        FOREIGN KEY(embedding_id, project_id, model_fingerprint) REFERENCES embedding_cache(id,
        project_id, model_fingerprint),
        CONSTRAINT chunk_replay UNIQUE(index_id, position),
        CONSTRAINT chunk_bounds CHECK(position >= 0 AND start_offset >= 0 AND end_offset >
        start_offset AND length(text) BETWEEN 1 AND 12000 AND token_count BETWEEN 1 AND 220),
        CONSTRAINT chunk_page CHECK(page IS NULL OR page BETWEEN 1 AND 200))""")
    op.execute("CREATE INDEX ix_document_chunks_project_id ON document_chunks(project_id)")
    op.execute("CREATE INDEX ix_document_chunks_index_id ON document_chunks(index_id)")
    for table in ("embedding_cache", "document_chunks"):
        op.execute(f"""CREATE TRIGGER immutable_{table} BEFORE UPDATE ON {table}
            FOR EACH ROW EXECUTE FUNCTION protect_research_snapshot()""")
    op.execute("""ALTER TABLE jobs ADD COLUMN index_id uuid,
        ADD CONSTRAINT job_index_scope FOREIGN KEY(index_id, project_id, document_id)
            REFERENCES document_indexes(id, project_id, document_id),
        ADD CONSTRAINT job_index_kind CHECK((kind = 'indexing' AND index_id IS NOT NULL AND
        document_id IS NOT NULL)
            OR (kind <> 'indexing' AND index_id IS NULL))""")
    op.execute("CREATE INDEX ix_jobs_index_id ON jobs(index_id)")
    op.execute("ALTER TABLE jobs DROP CONSTRAINT job_kind, DROP CONSTRAINT job_document_kind")
    op.execute("""
        ALTER TABLE jobs ADD CONSTRAINT job_kind
        CHECK(kind IN ('diagnostic','run','ingestion','indexing')),
        ADD CONSTRAINT job_document_kind CHECK(document_id IS NULL OR (kind IN
        ('ingestion','indexing') AND run_id IS NULL))""")


def downgrade() -> None:
    op.execute("DELETE FROM jobs WHERE kind='indexing'")
    op.execute("ALTER TABLE jobs DROP COLUMN index_id")
    op.execute("ALTER TABLE jobs DROP CONSTRAINT job_kind, DROP CONSTRAINT job_document_kind")
    op.execute("""
        ALTER TABLE jobs ADD CONSTRAINT job_kind CHECK(kind IN ('diagnostic','run','ingestion')),
        ADD CONSTRAINT job_document_kind CHECK(document_id IS NULL OR (kind = 'ingestion' AND
        run_id IS NULL))""")
    op.execute("DROP TABLE document_chunks")
    op.execute("DROP TABLE embedding_cache")
    op.execute("DROP TABLE document_indexes")
    op.execute("ALTER TABLE document_snapshots DROP CONSTRAINT snapshot_scope")
