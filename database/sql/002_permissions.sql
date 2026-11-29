-- Scope all grants to the project database and its question table.
REVOKE ALL ON DATABASE educational_llm_benchmark FROM PUBLIC;
GRANT CONNECT ON DATABASE educational_llm_benchmark TO benchmark_app;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO benchmark_app;
REVOKE ALL ON TABLE public.questions FROM PUBLIC, benchmark_app;
GRANT SELECT, INSERT ON TABLE public.questions TO benchmark_app;
GRANT UPDATE (is_active) ON TABLE public.questions TO benchmark_app;
