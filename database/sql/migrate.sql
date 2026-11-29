\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout = '5s';
\set allow_missing true
\ir check_schema.sql
\ir 001_questions.sql
\ir 003_evaluation_tables.sql
-- Historical grants 002/004/005 are retained, but only the current policy is applied.
\ir 006_project_permissions.sql
\set allow_missing false
\ir check_schema.sql
COMMIT;
\set operation migrate
\ir log_operation.sql
