REVOKE ALL ON TABLE public.models, public.eval_runs, public.eval_results FROM PUBLIC, benchmark_app;
REVOKE ALL ON SEQUENCE public.models_id_seq, public.eval_results_id_seq FROM PUBLIC, benchmark_app;

GRANT SELECT ON TABLE public.models TO benchmark_app;
GRANT SELECT, INSERT ON TABLE public.eval_runs, public.eval_results TO benchmark_app;
GRANT UPDATE (
    status, progress_done, correct_count, invalid_count, api_error_count, accuracy,
    total_tokens_in, total_tokens_out, avg_latency_ms, error_msg, started_at, finished_at
) ON TABLE public.eval_runs TO benchmark_app;
GRANT UPDATE (
    prompt_text, raw_output, parsed_answer, is_correct, error_type, error_msg,
    latency_ms, tokens_in, tokens_out
) ON TABLE public.eval_results TO benchmark_app;
GRANT USAGE ON SEQUENCE public.eval_results_id_seq TO benchmark_app;
