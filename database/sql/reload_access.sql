\set ON_ERROR_STOP on
DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_hba_file_rules WHERE error IS NOT NULL) THEN
        RAISE EXCEPTION 'Invalid HBA configuration; not reloading';
    END IF;
    IF (SELECT count(*) FROM pg_hba_file_rules WHERE rule_number <= 6) <> 6
       OR EXISTS (
        WITH expected(rule_number, type, database, auth_method) AS (VALUES
          (1, 'local', ARRAY['educational_llm_benchmark'], 'scram-sha-256'),
          (2, 'host', ARRAY['educational_llm_benchmark'], 'scram-sha-256'),
          (3, 'local', ARRAY['all'], 'reject'), (4, 'host', ARRAY['all'], 'reject'),
          (5, 'local', ARRAY['replication'], 'reject'), (6, 'host', ARRAY['replication'], 'reject')
        )
        SELECT FROM expected e JOIN pg_hba_file_rules a USING (rule_number)
        WHERE (a.type, a.database, a.auth_method, a.user_name)
          IS DISTINCT FROM (e.type, e.database, e.auth_method, ARRAY['admin','benchmark_app'])
          OR (a.type = 'host' AND a.address IS DISTINCT FROM 'all')
    ) THEN RAISE EXCEPTION 'Project HBA rules must be the first six rules'; END IF;
END $$;
SELECT set_config('benchmark.before_reload', pg_conf_load_time()::text, false);
SELECT pg_reload_conf() AS reloaded
\gset
\if :reloaded
\else
    DO $$ BEGIN RAISE EXCEPTION 'Configuration reload failed'; END $$;
\endif
DO $$
BEGIN
    FOR attempt IN 1..50 LOOP
        PERFORM pg_sleep(0.1);
        IF pg_conf_load_time() > current_setting('benchmark.before_reload')::timestamptz THEN RETURN; END IF;
    END LOOP;
    RAISE EXCEPTION 'Configuration reload has not been observed';
END $$;
\set operation reload-project-access
\ir log_operation.sql
