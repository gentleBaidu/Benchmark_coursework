\set ON_ERROR_STOP on
BEGIN;
\ir check_schema.sql
\ir 006_project_permissions.sql
COMMIT;
\set operation grant-access
\ir log_operation.sql
