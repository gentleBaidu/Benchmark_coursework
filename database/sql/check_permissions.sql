DO $$
DECLARE role_count integer;
BEGIN
    SELECT count(*) INTO role_count FROM pg_roles WHERE rolname IN ('admin', 'benchmark_app')
      AND rolcanlogin AND NOT (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls);
    IF role_count <> 2 OR EXISTS (SELECT FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.member
                                 WHERE r.rolname IN ('admin', 'benchmark_app')) THEN
        RAISE EXCEPTION 'Project role attributes or memberships differ';
    END IF;
    IF NOT has_table_privilege('benchmark_app', 'public.questions', 'SELECT')
       OR has_schema_privilege('benchmark_app', 'public', 'CREATE')
       OR EXISTS (
          SELECT FROM pg_class c CROSS JOIN unnest(ARRAY['INSERT','UPDATE','DELETE','TRUNCATE','REFERENCES','TRIGGER']) p
          WHERE c.oid = 'public.questions'::regclass AND has_table_privilege('benchmark_app', c.oid, p)
       ) OR EXISTS (
          SELECT FROM pg_attribute a CROSS JOIN unnest(ARRAY['INSERT','UPDATE','REFERENCES']) p
          WHERE a.attrelid = 'public.questions'::regclass AND a.attnum > 0 AND NOT a.attisdropped
            AND has_column_privilege('benchmark_app', a.attrelid, a.attnum, p)
       ) THEN RAISE EXCEPTION 'Application question permissions differ';
    END IF;
    IF EXISTS (
        SELECT FROM unnest(ARRAY['public.models','public.eval_runs','public.eval_results']) t
        CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE','DELETE']) p
        WHERE NOT has_table_privilege('benchmark_app', t, p)
    ) OR EXISTS (
        SELECT FROM unnest(ARRAY['public.models','public.eval_runs','public.eval_results']) t
        CROSS JOIN unnest(ARRAY['TRUNCATE','REFERENCES','TRIGGER']) p
        WHERE has_table_privilege('benchmark_app', t, p)
    ) OR NOT has_sequence_privilege('benchmark_app', 'public.models_id_seq', 'USAGE')
      OR NOT has_sequence_privilege('benchmark_app', 'public.eval_results_id_seq', 'USAGE') THEN
        RAISE EXCEPTION 'Application evaluation permissions differ';
    END IF;
END $$;
