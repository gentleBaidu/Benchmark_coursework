\set ON_ERROR_STOP on
-- Connect as the bootstrap administrator to dbname=postgres.
DO $$
BEGIN
    IF NOT (SELECT rolsuper FROM pg_roles WHERE rolname = current_user) THEN
        RAISE EXCEPTION 'Initialization requires a PostgreSQL superuser';
    END IF;
    IF EXISTS (SELECT 1 FROM pg_database WHERE datname = 'educational_llm_benchmark'
               AND pg_get_userbyid(datdba) <> 'admin') THEN
        RAISE EXCEPTION 'Existing database has another owner; refusing to take it over';
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname IN ('admin', 'benchmark_app')
               AND (NOT rolcanlogin OR rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls))
       OR EXISTS (SELECT 1 FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.member
                  WHERE r.rolname IN ('admin', 'benchmark_app')) THEN
        RAISE EXCEPTION 'Existing project roles have unexpected privileges or memberships';
    END IF;
END $$;
SELECT EXISTS (SELECT FROM pg_roles WHERE rolname = 'admin') AS has_admin,
       EXISTS (SELECT FROM pg_roles WHERE rolname = 'benchmark_app') AS has_app,
       EXISTS (SELECT FROM pg_database WHERE datname = 'educational_llm_benchmark') AS has_database
\gset
BEGIN;
\if :has_admin
\else
    \set role admin
    \ir 000_create_role.sql
\endif
\if :has_app
\else
    \set role benchmark_app
    \ir 000_create_role.sql
\endif
COMMIT;
\if :has_database
\else
    \ir 000_create_database.sql
\endif
-- Existing passwords are never reset. These connections check the saved credentials.
\connect service=benchmark-admin
DO $$ BEGIN
    IF current_database() <> 'educational_llm_benchmark' OR current_user <> 'admin' THEN
        RAISE EXCEPTION 'benchmark-admin points to the wrong database or role';
    END IF;
END $$;
\connect service=benchmark-app
DO $$ BEGIN
    IF current_database() <> 'educational_llm_benchmark' OR current_user <> 'benchmark_app' THEN
        RAISE EXCEPTION 'benchmark-app points to the wrong database or role';
    END IF;
END $$;
\set operation init
\ir log_operation.sql
