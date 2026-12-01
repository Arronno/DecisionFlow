"""Approved local drafts and durable ticket operation replay."""

from alembic import op

revision = "0011_local_tickets"
down_revision = "0010_report_revisions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""ALTER TABLE report_reviews ADD CONSTRAINT review_ticket_scope
        UNIQUE(id, run_id, project_id, revision)""")
    op.execute("""CREATE TABLE local_tickets (
        id uuid PRIMARY KEY, created_at timestamptz NOT NULL DEFAULT now(),
        project_id uuid NOT NULL REFERENCES projects(id), run_id uuid NOT NULL,
        revision integer NOT NULL, proposal_id uuid NOT NULL, review_id uuid NOT NULL,
        payload jsonb NOT NULL,
        CONSTRAINT ticket_scope UNIQUE(id, project_id),
        CONSTRAINT ticket_proposal UNIQUE(run_id, revision, proposal_id),
        FOREIGN KEY(run_id, project_id, revision)
            REFERENCES report_revisions(run_id, project_id, revision),
        FOREIGN KEY(review_id, run_id, project_id, revision)
            REFERENCES report_reviews(id, run_id, project_id, revision),
        CONSTRAINT ticket_size CHECK(revision > 0 AND octet_length(payload::text) <= 120000))""")
    op.execute("""CREATE TABLE ticket_operations (
        id uuid PRIMARY KEY, created_at timestamptz NOT NULL DEFAULT now(),
        project_id uuid NOT NULL REFERENCES projects(id), operation_key varchar(120) NOT NULL,
        ticket_id uuid NOT NULL,
        FOREIGN KEY(ticket_id, project_id) REFERENCES local_tickets(id, project_id),
        CONSTRAINT ticket_operation_key UNIQUE(project_id, operation_key))""")
    for table in ("local_tickets", "ticket_operations"):
        op.execute(f"CREATE INDEX ix_{table}_project_id ON {table}(project_id)")
        op.execute(f"""CREATE TRIGGER immutable_{table} BEFORE UPDATE ON {table}
            FOR EACH ROW EXECUTE FUNCTION protect_research_snapshot()""")


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
        IF EXISTS(SELECT 1 FROM local_tickets) THEN
            RAISE EXCEPTION 'Local tickets require explicit export/removal before downgrade';
        END IF; END $$""")
    op.execute("DROP TABLE ticket_operations")
    op.execute("DROP TABLE local_tickets")
    op.execute("ALTER TABLE report_reviews DROP CONSTRAINT review_ticket_scope")
