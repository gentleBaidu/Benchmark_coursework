\set ON_ERROR_STOP on
BEGIN;
\ir check_schema.sql
DO $$
BEGIN
    IF NOT (SELECT rolsuper FROM pg_roles WHERE rolname = current_user) THEN
        RAISE EXCEPTION 'Account scoping requires a PostgreSQL superuser';
    END IF;
    IF EXISTS (SELECT FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.member
               WHERE r.rolname IN ('admin', 'benchmark_app'))
       OR EXISTS (SELECT FROM pg_database WHERE datname <> 'educational_llm_benchmark'
                  AND pg_get_userbyid(datdba) IN ('admin', 'benchmark_app'))
       OR EXISTS (SELECT FROM pg_stat_activity WHERE usename IN ('admin', 'benchmark_app')
                  AND datname IS DISTINCT FROM 'educational_llm_benchmark') THEN
        RAISE EXCEPTION 'Project roles have outside memberships, ownership or sessions';
    END IF;
END $$;
ALTER ROLE admin NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
ALTER ROLE benchmark_app NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
SELECT format('REVOKE ALL PRIVILEGES ON DATABASE %I FROM admin, benchmark_app', datname)
FROM pg_database WHERE datname <> 'educational_llm_benchmark'
\gexec
\ir 006_project_permissions.sql
COMMIT;
\set operation scope-role-grants
\ir log_operation.sql
