"""Project-scoped source versions and replay-safe evidence."""

from alembic import op

revision = "0003_research_sources"
down_revision = "0002_model_gate"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""CREATE TABLE sources (
        id uuid PRIMARY KEY, created_at timestamptz NOT NULL DEFAULT now(),
        project_id uuid NOT NULL REFERENCES projects(id),
        canonical_url varchar(2048) NOT NULL, final_url varchar(2048) NOT NULL,
        title varchar(200) NOT NULL, content_hash varchar(64) NOT NULL,
        snapshot text NOT NULL, fetched_at timestamptz NOT NULL,
        CONSTRAINT source_scope UNIQUE(id, project_id),
        CONSTRAINT source_size CHECK(length(snapshot) BETWEEN 1 AND 100000))""")
    op.execute("CREATE INDEX ix_sources_project_id ON sources(project_id)")
    op.execute("CREATE INDEX source_cache ON sources(project_id, canonical_url, fetched_at)")
    op.execute("""CREATE TABLE evidence (
        id uuid PRIMARY KEY, created_at timestamptz NOT NULL DEFAULT now(),
        project_id uuid NOT NULL REFERENCES projects(id), run_id uuid NOT NULL,
        source_id uuid NOT NULL, excerpt text NOT NULL, locator varchar(200) NOT NULL,
        relevance double precision NOT NULL, retrieved_at timestamptz NOT NULL,
        FOREIGN KEY(run_id, project_id) REFERENCES runs(id, project_id),
        FOREIGN KEY(source_id, project_id) REFERENCES sources(id, project_id),
        CONSTRAINT evidence_replay UNIQUE(run_id, source_id),
        CONSTRAINT evidence_size CHECK(length(excerpt) BETWEEN 1 AND 1200),
        CONSTRAINT evidence_relevance CHECK(relevance BETWEEN 0 AND 1))""")
    for column in ("project_id", "run_id", "source_id"):
        op.execute(f"CREATE INDEX ix_evidence_{column} ON evidence({column})")
    op.execute("""CREATE FUNCTION protect_research_snapshot() RETURNS trigger
        LANGUAGE plpgsql AS $$ BEGIN
        RAISE EXCEPTION 'Research snapshots and evidence are append-only'; END $$""")
    for table in ("sources", "evidence"):
        op.execute(f"""CREATE TRIGGER immutable_{table} BEFORE UPDATE ON {table}
            FOR EACH ROW EXECUTE FUNCTION protect_research_snapshot()""")


def downgrade() -> None:
    op.execute("DROP TABLE evidence")
    op.execute("DROP TABLE sources")
    op.execute("DROP FUNCTION protect_research_snapshot()")
