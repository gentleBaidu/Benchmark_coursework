-- Current policy: admin owns/manages the project; the application writes
-- evaluation data and can only read questions. Earlier migrations are retained.
REVOKE ALL PRIVILEGES ON DATABASE educational_llm_benchmark FROM PUBLIC, benchmark_app;
GRANT ALL PRIVILEGES ON DATABASE educational_llm_benchmark TO admin WITH GRANT OPTION;
GRANT CONNECT ON DATABASE educational_llm_benchmark TO benchmark_app;

REVOKE ALL PRIVILEGES ON SCHEMA public FROM PUBLIC, benchmark_app;
GRANT ALL PRIVILEGES ON SCHEMA public TO admin WITH GRANT OPTION;
GRANT USAGE ON SCHEMA public TO benchmark_app;
GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA public TO admin WITH GRANT OPTION;
GRANT ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public TO admin WITH GRANT OPTION;
GRANT ALL PRIVILEGES ON ALL FUNCTIONS IN SCHEMA public TO admin WITH GRANT OPTION;

REVOKE ALL PRIVILEGES ON TABLE public.questions, public.models,
    public.eval_runs, public.eval_results FROM PUBLIC, benchmark_app;
-- Table-level REVOKE does not remove the old column-level UPDATE grant.
REVOKE ALL PRIVILEGES (id, subject, question_type, stem, options,
    answer_keys, images, is_active) ON TABLE public.questions FROM PUBLIC, benchmark_app;
GRANT SELECT ON TABLE public.questions TO benchmark_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.models,
    public.eval_runs, public.eval_results TO benchmark_app;

REVOKE ALL PRIVILEGES ON SEQUENCE public.models_id_seq,
    public.eval_results_id_seq FROM PUBLIC, benchmark_app;
GRANT USAGE ON SEQUENCE public.models_id_seq, public.eval_results_id_seq TO benchmark_app;
