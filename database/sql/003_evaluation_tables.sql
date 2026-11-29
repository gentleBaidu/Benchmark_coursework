-- Evaluation schema v1. No seed models or tasks are created by this migration.
CREATE OR REPLACE FUNCTION public.evaluation_array_valid(items text[], item_pattern text)
RETURNS boolean LANGUAGE sql IMMUTABLE STRICT
SET search_path = pg_catalog
AS $$
    SELECT cardinality(items) > 0
       AND array_ndims(items) = 1 AND array_lower(items, 1) = 1
       AND NOT EXISTS (
           SELECT 1 FROM unnest(items) AS entries(value)
           WHERE value IS NULL OR value !~ item_pattern
       )
       AND cardinality(items) = (SELECT count(DISTINCT value) FROM unnest(items) AS entries(value));
$$;

CREATE TABLE IF NOT EXISTS public.models (
    id bigserial PRIMARY KEY,
    code text NOT NULL UNIQUE CHECK (code ~ '[^[:space:]]'),
    name text NOT NULL CHECK (name ~ '[^[:space:]]'),
    provider text NOT NULL CHECK (provider IN ('mock', 'openai', 'vllm', 'ollama', 'local')),
    api_base text CHECK (api_base IS NULL OR api_base ~ '^https?://[^[:space:]]+$'),
    model_name text CHECK (model_name IS NULL OR model_name ~ '[^[:space:]]'),
    params jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(params) = 'object'),
    is_local boolean NOT NULL DEFAULT false,
    enabled boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT models_call_config CHECK (
        provider = 'mock'
        OR (model_name IS NOT NULL AND (provider = 'local' OR api_base IS NOT NULL))
    )
);

CREATE TABLE IF NOT EXISTS public.eval_runs (
    id text PRIMARY KEY CHECK (id ~ '^[A-Za-z0-9_-]+$'),
    model_id bigint NOT NULL REFERENCES public.models(id) ON DELETE RESTRICT,
    subject text NOT NULL CHECK (subject IN ('history', 'politics', 'geography')),
    sample_size integer NOT NULL CHECK (sample_size > 0),
    question_ids text[] NOT NULL CHECK (
        public.evaluation_array_valid(question_ids, '^(history|politics|geography):[A-Za-z0-9_-]+$')
    ),
    prompt_version text NOT NULL DEFAULT 'v1' CHECK (prompt_version ~ '[^[:space:]]'),
    params jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(params) = 'object'),
    status text NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'running', 'succeeded', 'failed', 'cancelled')),
    progress_total integer NOT NULL,
    progress_done integer NOT NULL DEFAULT 0,
    correct_count integer NOT NULL DEFAULT 0 CHECK (correct_count >= 0),
    invalid_count integer NOT NULL DEFAULT 0 CHECK (invalid_count >= 0),
    api_error_count integer NOT NULL DEFAULT 0 CHECK (api_error_count >= 0),
    accuracy numeric(5,4) CHECK (accuracy BETWEEN 0 AND 1),
    total_tokens_in bigint DEFAULT 0 CHECK (total_tokens_in >= 0),
    total_tokens_out bigint DEFAULT 0 CHECK (total_tokens_out >= 0),
    avg_latency_ms integer CHECK (avg_latency_ms >= 0),
    error_msg text,
    created_at timestamptz NOT NULL DEFAULT now(),
    started_at timestamptz,
    finished_at timestamptz,
    CONSTRAINT eval_runs_sample_count CHECK (
        sample_size = cardinality(question_ids) AND progress_total = sample_size
    ),
    CONSTRAINT eval_runs_progress CHECK (
        progress_done BETWEEN 0 AND progress_total
        AND correct_count::bigint + invalid_count + api_error_count <= progress_done
    ),
    CONSTRAINT eval_runs_finish CHECK (
        (status IN ('succeeded', 'failed', 'cancelled')) = (finished_at IS NOT NULL)
        AND (status <> 'succeeded' OR progress_done = progress_total)
        AND (status = 'failed' OR error_msg IS NULL)
    ),
    CONSTRAINT eval_runs_times CHECK (
        (started_at IS NULL OR started_at >= created_at)
        AND (finished_at IS NULL OR finished_at >= created_at)
        AND (started_at IS NULL OR finished_at IS NULL OR finished_at >= started_at)
    )
);

CREATE INDEX IF NOT EXISTS eval_runs_created_at_idx ON public.eval_runs (created_at DESC);
CREATE INDEX IF NOT EXISTS eval_runs_status_idx ON public.eval_runs (status);
CREATE INDEX IF NOT EXISTS eval_runs_model_id_idx ON public.eval_runs (model_id);

CREATE TABLE IF NOT EXISTS public.eval_results (
    id bigserial PRIMARY KEY,
    run_id text NOT NULL REFERENCES public.eval_runs(id) ON DELETE CASCADE,
    question_id text NOT NULL REFERENCES public.questions(id) ON DELETE RESTRICT,
    prompt_text text NOT NULL CHECK (prompt_text ~ '[^[:space:]]'),
    raw_output text,
    parsed_answer text[] CHECK (
        parsed_answer IS NULL OR public.evaluation_array_valid(parsed_answer, '^[A-Z]$')
    ),
    is_correct boolean,
    error_type text NOT NULL DEFAULT '' CHECK (error_type IN ('', 'empty', 'invalid_format', 'api_error')),
    error_msg text,
    latency_ms integer CHECK (latency_ms >= 0),
    tokens_in integer CHECK (tokens_in >= 0),
    tokens_out integer CHECK (tokens_out >= 0),
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT eval_results_run_question UNIQUE (run_id, question_id),
    CONSTRAINT eval_results_outcome CHECK (
        CASE error_type
            WHEN '' THEN parsed_answer IS NOT NULL AND is_correct IS NOT NULL
                AND raw_output IS NOT NULL AND raw_output ~ '[^[:space:]]'
            WHEN 'empty' THEN parsed_answer IS NULL AND is_correct IS FALSE
                AND (raw_output IS NULL OR raw_output !~ '[^[:space:]]')
            WHEN 'invalid_format' THEN parsed_answer IS NULL AND is_correct IS FALSE
                AND raw_output IS NOT NULL AND raw_output ~ '[^[:space:]]'
            WHEN 'api_error' THEN parsed_answer IS NULL AND is_correct IS NULL
            ELSE false
        END
    )
);

CREATE INDEX IF NOT EXISTS eval_results_question_id_idx ON public.eval_results (question_id);

-- Cross-table validation belongs in triggers, not CHECK constraints.
CREATE OR REPLACE FUNCTION public.validate_eval_run_snapshot()
RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog
AS $$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        IF NEW.question_ids IS NOT DISTINCT FROM OLD.question_ids
           AND NEW.subject IS NOT DISTINCT FROM OLD.subject
           AND NEW.model_id IS NOT DISTINCT FROM OLD.model_id THEN
            RETURN NEW;
        END IF;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM public.models WHERE id = NEW.model_id) THEN
        RAISE EXCEPTION 'Model does not exist' USING ERRCODE = '23503';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM public.models WHERE id = NEW.model_id AND enabled) THEN
        RAISE EXCEPTION 'Model is disabled' USING ERRCODE = '23514';
    END IF;
    IF EXISTS (
        SELECT 1 FROM unnest(NEW.question_ids) AS selected(id)
        LEFT JOIN public.questions q ON q.id = selected.id
        WHERE q.id IS NULL
    ) THEN
        RAISE EXCEPTION 'Snapshot contains a missing question' USING ERRCODE = '23503';
    END IF;
    IF EXISTS (
        SELECT 1 FROM public.questions
        WHERE id = ANY(NEW.question_ids) AND (subject <> NEW.subject OR NOT is_active)
    ) THEN
        RAISE EXCEPTION 'Snapshot requires enabled questions from the selected subject' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS eval_runs_validate_snapshot ON public.eval_runs;
CREATE TRIGGER eval_runs_validate_snapshot
BEFORE INSERT OR UPDATE OF model_id, subject, question_ids ON public.eval_runs
FOR EACH ROW EXECUTE FUNCTION public.validate_eval_run_snapshot();

CREATE OR REPLACE FUNCTION public.validate_eval_result_membership()
RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog
AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM public.eval_runs WHERE id = NEW.run_id) THEN
        RAISE EXCEPTION 'Run does not exist' USING ERRCODE = '23503';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM public.eval_runs WHERE id = NEW.run_id AND NEW.question_id = ANY(question_ids)
    ) THEN
        RAISE EXCEPTION 'Question is not in the run snapshot' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS eval_results_validate_membership ON public.eval_results;
CREATE TRIGGER eval_results_validate_membership
BEFORE INSERT OR UPDATE OF run_id, question_id ON public.eval_results
FOR EACH ROW EXECUTE FUNCTION public.validate_eval_result_membership();

COMMENT ON COLUMN public.eval_runs.params IS 'Final merged runtime parameters; never include API keys.';
COMMENT ON COLUMN public.eval_runs.question_ids IS 'Fixed ordered question selection. Missing result rows are unprocessed questions.';
COMMENT ON COLUMN public.eval_runs.accuracy IS 'correct_count / (progress_done - api_error_count), rounded to four decimals; NULL for zero denominator.';
COMMENT ON COLUMN public.eval_results.parsed_answer IS 'Normalized distinct answer labels; compare multiple-choice answers as sets.';
COMMENT ON COLUMN public.eval_results.tokens_in IS 'NULL means usage is unknown; zero means a measured zero.';
COMMENT ON COLUMN public.eval_results.tokens_out IS 'NULL means usage is unknown; zero means a measured zero.';
