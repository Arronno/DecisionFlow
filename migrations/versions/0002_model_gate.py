"""Durable diagnostic progress, provider attempts, and global concurrency gate."""

from alembic import op

revision = "0002_model_gate"
down_revision = "0001_foundation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
ALTER TABLE runs
 ADD COLUMN idempotency_key varchar(200),
 ADD COLUMN result jsonb NOT NULL DEFAULT '{}',
 ADD COLUMN next_retry_at timestamptz,
 ADD COLUMN stop_reason varchar(50),
 ADD COLUMN active_since timestamptz,
 ADD COLUMN remaining_seconds double precision NOT NULL DEFAULT 600,
 ADD COLUMN node_attempts integer NOT NULL DEFAULT 0,
 ADD COLUMN resume_count integer NOT NULL DEFAULT 0,
 ADD COLUMN event_sequence integer NOT NULL DEFAULT 0,
 ADD CONSTRAINT run_idempotency UNIQUE(project_id, idempotency_key)
""")
    op.execute("ALTER TABLE runs DROP CONSTRAINT run_status")
    op.execute("""ALTER TABLE runs ADD CONSTRAINT run_status CHECK (
status IN ('queued','running','awaiting_review','paused_quota',
'approved','rejected','failed','cancelled','succeeded'))""")
    op.execute("""ALTER TABLE llm_attempts
ADD COLUMN provider_label varchar(100) NOT NULL DEFAULT 'mock',
ADD COLUMN error_category varchar(50),
ADD COLUMN usage_details jsonb NOT NULL DEFAULT '{}',
ADD COLUMN finished_at timestamptz""")
    op.execute("CREATE INDEX ix_llm_attempts_provider_label ON llm_attempts(provider_label)")
    op.execute("""CREATE TABLE provider_gates (
label varchar(100) PRIMARY KEY, active_attempt uuid,
active_until timestamptz, cooldown_until timestamptz)""")


def downgrade() -> None:
    op.execute("DROP TABLE provider_gates")
    op.execute("DROP INDEX ix_llm_attempts_provider_label")
    op.execute("""ALTER TABLE llm_attempts DROP COLUMN provider_label,
DROP COLUMN error_category, DROP COLUMN usage_details, DROP COLUMN finished_at""")
    op.execute("UPDATE runs SET status='failed' WHERE status='succeeded'")
    op.execute("ALTER TABLE runs DROP CONSTRAINT run_status")
    op.execute("""ALTER TABLE runs ADD CONSTRAINT run_status CHECK (
status IN ('queued','running','awaiting_review','paused_quota',
'approved','rejected','failed','cancelled'))""")
    op.execute("""ALTER TABLE runs DROP CONSTRAINT run_idempotency,
DROP COLUMN idempotency_key, DROP COLUMN result, DROP COLUMN next_retry_at,
DROP COLUMN stop_reason, DROP COLUMN active_since, DROP COLUMN remaining_seconds,
DROP COLUMN node_attempts, DROP COLUMN resume_count, DROP COLUMN event_sequence""")
