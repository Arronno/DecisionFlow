"""Persist immutable research report revisions and bind reviews to them."""

from alembic import op

revision = "0010_report_revisions"
down_revision = "0009_report_reviews"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""CREATE TABLE report_revisions (
        run_id uuid NOT NULL, project_id uuid NOT NULL, revision integer NOT NULL,
        report jsonb NOT NULL,
        PRIMARY KEY(run_id, project_id, revision),
        FOREIGN KEY(run_id, project_id) REFERENCES runs(id, project_id),
        CONSTRAINT report_revision_positive CHECK(revision > 0))""")
    op.execute("""INSERT INTO report_revisions (run_id, project_id, revision, report)
        SELECT id, project_id, 1, result->'report' FROM runs
        WHERE effective_config->>'workflow' = 'research' AND result ? 'report'""")
    op.execute("""CREATE TRIGGER immutable_report_revisions BEFORE UPDATE ON report_revisions
        FOR EACH ROW EXECUTE FUNCTION protect_research_snapshot()""")
    op.execute("""ALTER TABLE report_reviews
        DROP CONSTRAINT one_report_review_per_run,
        DROP CONSTRAINT report_review_decision,
        ADD CONSTRAINT one_report_review_per_revision UNIQUE(run_id, revision),
        ADD CONSTRAINT report_review_idempotency UNIQUE(run_id, idempotency_key),
        ADD CONSTRAINT report_review_decision CHECK(decision IN ('approve','reject','revise')),
        ADD CONSTRAINT report_review_feedback CHECK(decision <> 'revise' OR trim(feedback) <> ''),
        ADD FOREIGN KEY (run_id, project_id, revision)
            REFERENCES report_revisions (run_id, project_id, revision)""")
    op.execute("""ALTER TABLE memories ADD COLUMN source_report_revision integer,
        ADD FOREIGN KEY (source_run_id, project_id, source_report_revision)
            REFERENCES report_revisions (run_id, project_id, revision),
        ADD CONSTRAINT memory_revision_source CHECK(
            source_report_revision IS NULL OR source_run_id IS NOT NULL)""")


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
        IF EXISTS(SELECT 1 FROM report_reviews WHERE decision = 'revise')
            OR EXISTS(SELECT 1 FROM report_revisions WHERE revision > 1) THEN
            RAISE EXCEPTION 'Report revision history requires explicit export/removal';
        END IF; END $$""")
    op.execute("ALTER TABLE memories DROP COLUMN source_report_revision")
    op.execute("""ALTER TABLE report_reviews
        DROP CONSTRAINT report_reviews_run_id_project_id_revision_fkey,
        DROP CONSTRAINT one_report_review_per_revision,
        DROP CONSTRAINT report_review_idempotency,
        DROP CONSTRAINT report_review_decision,
        DROP CONSTRAINT report_review_feedback,
        ADD CONSTRAINT one_report_review_per_run UNIQUE(run_id),
        ADD CONSTRAINT report_review_decision CHECK(decision IN ('approve','reject'))""")
    op.execute("DROP TABLE report_revisions")
