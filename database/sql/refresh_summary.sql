\set ON_ERROR_STOP on
BEGIN;
SELECT id FROM public.eval_runs WHERE id = :'run_id' FOR UPDATE;
\ir refresh_run_summary.sql
COMMIT;
\set operation refresh-summary
\ir log_operation.sql
