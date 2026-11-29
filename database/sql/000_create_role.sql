-- psql -v role=admin (or benchmark_app). The password is prompted, not an argument.
CREATE ROLE :"role" WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE
    INHERIT NOREPLICATION NOBYPASSRLS;
\password :role
