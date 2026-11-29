\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout = '5s';
\ir check_schema.sql
\ir stage_questions.sql
\ir merge_questions.sql
SELECT pg_temp.merge_questions() AS operation_details
\gset
COMMIT;
\set operation import-questions
\ir log_operation.sql
