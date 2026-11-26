"""Approved memory provenance and immutable conversation continuity."""

from alembic import op

revision = "0008_memory_context"
down_revision = "0007_knowledge_retrieval"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE runs ADD CONSTRAINT run_thread_scope UNIQUE(id, thread_id, project_id)")
    op.execute("""CREATE TABLE memories (
        id uuid PRIMARY KEY, created_at timestamptz NOT NULL DEFAULT now(),
        project_id uuid NOT NULL REFERENCES projects(id), kind varchar(30) NOT NULL,
        content text NOT NULL, source_run_id uuid, supersedes_id uuid,
        CONSTRAINT memory_scope UNIQUE(id, project_id),
        FOREIGN KEY(source_run_id, project_id) REFERENCES runs(id, project_id),
        FOREIGN KEY(supersedes_id, project_id) REFERENCES memories(id, project_id),
        CONSTRAINT memory_kind CHECK(
            kind IN ('preference','decision','research_summary','recommendation')),
        CONSTRAINT memory_content CHECK(length(trim(content)) BETWEEN 1 AND 1000),
        CONSTRAINT memory_provenance CHECK((kind = 'preference') = (source_run_id IS NULL)))""")
    op.execute("""CREATE TABLE memory_decisions (
        id uuid PRIMARY KEY, created_at timestamptz NOT NULL DEFAULT now(),
        project_id uuid NOT NULL REFERENCES projects(id), memory_id uuid NOT NULL UNIQUE,
        decision varchar(10) NOT NULL, actor varchar(100) NOT NULL, reason varchar(1000) NOT NULL,
        FOREIGN KEY(memory_id, project_id) REFERENCES memories(id, project_id),
        CONSTRAINT memory_decision CHECK(decision IN ('approved','rejected')),
        CONSTRAINT memory_approval_actor CHECK(
            length(trim(actor)) > 0 AND length(trim(reason)) > 0))""")
    op.execute("""CREATE TABLE conversation_turns (
        id uuid PRIMARY KEY, created_at timestamptz NOT NULL DEFAULT now(),
        project_id uuid NOT NULL REFERENCES projects(id), thread_id uuid NOT NULL,
        run_id uuid NOT NULL UNIQUE, sequence integer NOT NULL,
        user_text text NOT NULL, assistant_text text NOT NULL,
        FOREIGN KEY(thread_id, project_id) REFERENCES threads(id, project_id),
        FOREIGN KEY(run_id, thread_id, project_id) REFERENCES runs(id, thread_id, project_id),
        CONSTRAINT conversation_sequence UNIQUE(thread_id, sequence),
        CONSTRAINT conversation_size CHECK(sequence > 0 AND length(user_text) BETWEEN 1 AND 4000
            AND length(assistant_text) BETWEEN 1 AND 4000))""")
    op.execute("""CREATE TABLE conversation_summaries (
        id uuid PRIMARY KEY, created_at timestamptz NOT NULL DEFAULT now(),
        project_id uuid NOT NULL REFERENCES projects(id), thread_id uuid NOT NULL,
        version integer NOT NULL, through_sequence integer NOT NULL, content text NOT NULL,
        FOREIGN KEY(thread_id, project_id) REFERENCES threads(id, project_id),
        CONSTRAINT summary_version UNIQUE(thread_id, version),
        CONSTRAINT summary_coverage UNIQUE(thread_id, through_sequence),
        CONSTRAINT summary_size CHECK(version > 0 AND through_sequence > 0
            AND octet_length(content) BETWEEN 1 AND 2000))""")
    for table in ("memories", "memory_decisions", "conversation_turns", "conversation_summaries"):
        op.execute(f"CREATE INDEX ix_{table}_project_id ON {table}(project_id)")
        op.execute(f"""CREATE TRIGGER immutable_{table} BEFORE UPDATE ON {table}
            FOR EACH ROW EXECUTE FUNCTION protect_research_snapshot()""")


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
        IF EXISTS(SELECT 1 FROM memories) OR EXISTS(SELECT 1 FROM conversation_turns)
            OR EXISTS(SELECT 1 FROM conversation_summaries) THEN
            RAISE EXCEPTION 'Memory/history require explicit export/removal before downgrade';
        END IF; END $$""")
    for table in ("conversation_summaries", "conversation_turns", "memory_decisions", "memories"):
        op.execute(f"DROP TABLE {table}")

    op.execute("ALTER TABLE runs DROP CONSTRAINT run_thread_scope")
