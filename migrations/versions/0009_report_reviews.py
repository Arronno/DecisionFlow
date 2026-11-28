"""Store revision-bound operator reviews."""

from alembic import op

revision = "0009_report_reviews"
down_revision = "0008_memory_context"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("job_kind", "jobs", type_="check")
    op.create_check_constraint(
        "job_kind", "jobs", "kind IN ('diagnostic','run','ingestion','indexing','review')"
    )
    op.execute("""CREATE TABLE report_reviews (
        id uuid PRIMARY KEY, created_at timestamptz NOT NULL DEFAULT now(),
        project_id uuid NOT NULL, run_id uuid NOT NULL, revision integer NOT NULL,
        decision varchar(10) NOT NULL, feedback varchar(1000) NOT NULL,
        idempotency_key varchar(120) NOT NULL,
        FOREIGN KEY(run_id, project_id) REFERENCES runs(id, project_id),
        CONSTRAINT one_report_review_per_run UNIQUE(run_id),
        CONSTRAINT report_review_revision CHECK(revision > 0),
        CONSTRAINT report_review_decision CHECK(decision IN ('approve','reject')))""")
    op.execute("""CREATE TRIGGER immutable_report_reviews BEFORE UPDATE ON report_reviews
        FOR EACH ROW EXECUTE FUNCTION protect_research_snapshot()""")


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
        IF EXISTS(SELECT 1 FROM report_reviews) THEN
            RAISE EXCEPTION 'Report reviews require explicit export/removal before downgrade';
        END IF; END $$""")
    op.execute("DROP TABLE report_reviews")
    op.drop_constraint("job_kind", "jobs", type_="check")
    op.create_check_constraint(
        "job_kind", "jobs", "kind IN ('diagnostic','run','ingestion','indexing')"
    )
