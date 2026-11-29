-- Backend integration feedback: allow model registration and table-level run updates.
-- Existing SELECT/INSERT and result-column UPDATE grants remain in effect.
GRANT INSERT ON TABLE public.models TO benchmark_app;
GRANT USAGE ON SEQUENCE public.models_id_seq TO benchmark_app;
GRANT UPDATE ON TABLE public.eval_runs TO benchmark_app;
