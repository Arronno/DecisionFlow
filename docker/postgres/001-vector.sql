-- Runs only when PostgreSQL initializes a new data volume.
-- Application migrations will also ensure the extension exists in Stage 4.
CREATE EXTENSION IF NOT EXISTS vector;
