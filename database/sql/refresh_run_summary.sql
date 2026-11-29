-- psql variable run_id. In the SAME transaction, lock the run row before
-- inserting/updating results, then execute this statement. No commits here.
WITH target AS (SELECT :'run_id'::text AS id), stats AS (
    SELECT count(*)::integer AS done,
           count(*) FILTER (WHERE is_correct IS TRUE)::integer AS correct,
           count(*) FILTER (WHERE error_type IN ('empty', 'invalid_format'))::integer AS invalid,
           count(*) FILTER (WHERE error_type = 'api_error')::integer AS api_errors,
           CASE WHEN count(*) FILTER (WHERE tokens_in IS NULL) > 0 THEN NULL
                ELSE coalesce(sum(tokens_in), 0) END AS tokens_in,
           CASE WHEN count(*) FILTER (WHERE tokens_out IS NULL) > 0 THEN NULL
                ELSE coalesce(sum(tokens_out), 0) END AS tokens_out,
           round(avg(latency_ms))::integer AS avg_latency
    FROM public.eval_results WHERE run_id = (SELECT id FROM target)
)
UPDATE public.eval_runs AS runs
SET progress_done = stats.done, correct_count = stats.correct,
    invalid_count = stats.invalid, api_error_count = stats.api_errors,
    accuracy = round(stats.correct::numeric / nullif(stats.done - stats.api_errors, 0), 4),
    total_tokens_in = stats.tokens_in, total_tokens_out = stats.tokens_out,
    avg_latency_ms = stats.avg_latency
FROM stats, target WHERE runs.id = target.id;
