-- Metadata only; no credentials, question text or image bytes.
\if :{?operation_details}
\else
    \set operation_details '{}'
\endif
\set sql_sha256 `sha256sum database/sql/*.sql | sha256sum | cut -d' ' -f1`
\! mkdir -p database/logs
\if :SHELL_ERROR
    DO $$ BEGIN RAISE EXCEPTION 'Operation completed, but the log directory could not be created'; END $$;
\endif
\pset format unaligned
\pset tuples_only on
\o | tee -a database/logs/operations.jsonl
SELECT jsonb_build_object('time', clock_timestamp(), 'operation', :'operation',
       'status', 'success', 'sql_manifest_sha256', :'sql_sha256', 'details', :'operation_details'::jsonb);
\o
\if :SHELL_ERROR
    DO $$ BEGIN RAISE EXCEPTION 'Operation completed, but the operation log could not be written'; END $$;
\endif
\unset operation_details
