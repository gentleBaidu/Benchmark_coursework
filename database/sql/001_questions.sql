-- Version 001: the agreed eight-column question table, with image bytes inline.
-- This version is rerunnable. Future structural changes belong in new files.
CREATE OR REPLACE FUNCTION public.question_choices_valid(
    choice_options jsonb, answers text[], kind text
) RETURNS boolean
LANGUAGE plpgsql IMMUTABLE STRICT
SET search_path = pg_catalog
AS $$
DECLARE
    item jsonb;
    label text;
    labels text[] := ARRAY[]::text[];
    seen_answers text[] := ARRAY[]::text[];
BEGIN
    IF jsonb_typeof(choice_options) <> 'array' THEN RETURN false; END IF;
    IF jsonb_array_length(choice_options) NOT BETWEEN 2 AND 26 THEN RETURN false; END IF;
    FOR item IN SELECT value FROM jsonb_array_elements(choice_options) LOOP
        IF jsonb_typeof(item) <> 'object' THEN RETURN false; END IF;
        IF jsonb_typeof(item -> 'label') IS DISTINCT FROM 'string'
           OR jsonb_typeof(item -> 'text') IS DISTINCT FROM 'string'
           OR item - 'label' - 'text' <> '{}'::jsonb THEN
            RETURN false;
        END IF;
        label := item ->> 'label';
        IF length(label) <> 1 OR label !~ '^[A-Z]$' OR label = ANY(labels)
           OR (item ->> 'text') !~ '[^[:space:]]' THEN
            RETURN false;
        END IF;
        labels := array_append(labels, label);
    END LOOP;
    IF array_ndims(answers) IS DISTINCT FROM 1 OR array_lower(answers, 1) <> 1 THEN RETURN false; END IF;
    IF kind = 'single_choice' THEN
        IF cardinality(answers) <> 1 THEN RETURN false; END IF;
    ELSIF kind = 'multiple_choice' THEN
        IF cardinality(answers) < 2 THEN RETURN false; END IF;
    ELSE
        RETURN false;
    END IF;
    FOREACH label IN ARRAY answers LOOP
        IF label IS NULL OR NOT label = ANY(labels) OR label = ANY(seen_answers) THEN RETURN false; END IF;
        seen_answers := array_append(seen_answers, label);
    END LOOP;
    RETURN true;
END;
$$;

CREATE OR REPLACE FUNCTION public.question_images_valid(image_data bytea[])
RETURNS boolean LANGUAGE sql IMMUTABLE STRICT
SET search_path = pg_catalog
AS $$
    SELECT CASE
        WHEN cardinality(image_data) = 0 THEN true
        WHEN array_ndims(image_data) <> 1 OR array_lower(image_data, 1) <> 1 THEN false
        ELSE NOT EXISTS (
            SELECT 1 FROM unnest(image_data) AS elements(image)
            WHERE image IS NULL OR octet_length(image) = 0
        )
    END;
$$;

CREATE TABLE IF NOT EXISTS public.questions (
    id text PRIMARY KEY,
    subject text NOT NULL CHECK (subject IN ('history', 'politics', 'geography')),
    question_type text NOT NULL CHECK (question_type IN ('single_choice', 'multiple_choice')),
    stem text NOT NULL CHECK (stem ~ '[^[:space:]]'),
    options jsonb NOT NULL,
    answer_keys text[] NOT NULL,
    images bytea[] NOT NULL DEFAULT ARRAY[]::bytea[],
    is_active boolean NOT NULL DEFAULT true,
    CONSTRAINT questions_id_subject CHECK (id ~ ('^' || subject || ':[A-Za-z0-9_-]+$')),
    CONSTRAINT questions_choices CHECK (public.question_choices_valid(options, answer_keys, question_type)),
    CONSTRAINT questions_images CHECK (public.question_images_valid(images))
);

CREATE INDEX IF NOT EXISTS questions_active_subject_type_idx
    ON public.questions (subject, question_type) WHERE is_active;

COMMENT ON COLUMN public.questions.images IS
    'Ordered image bytes, including PNG/JPEG/SVG; empty array for text-only questions. No filesystem dependency when querying.';
