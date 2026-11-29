\set ON_ERROR_STOP on
-- The app role deliberately lacks TEMP privilege. Keep source data in a client
-- psql variable and compare it in a read-only CTE, without creating server objects.
\set expected `bash database/scripts/prepare-import.sh json`
\if :SHELL_ERROR
    DO $$ BEGIN RAISE EXCEPTION 'Could not prepare the source package'; END $$;
\endif
BEGIN READ ONLY;
\ir check_schema.sql
\ir check_permissions.sql
WITH source AS (
    SELECT document, document::jsonb AS doc, image_contents
    FROM jsonb_to_recordset(:'expected'::jsonb) AS rows(document text, image_contents jsonb)
), incoming AS (
    SELECT document, doc ->> 'id' AS id, doc ->> 'subject' AS subject,
           doc ->> 'question_type' AS question_type, doc ->> 'stem' AS stem, doc -> 'options' AS options,
           ARRAY(SELECT value FROM jsonb_array_elements_text(doc -> 'answer_keys') WITH ORDINALITY a(value, pos) ORDER BY pos) AS answer_keys,
           ARRAY(SELECT decode(value, 'base64') FROM jsonb_array_elements_text(image_contents) WITH ORDINALITY a(value, pos) ORDER BY pos) AS images
    FROM source
)
SELECT NOT EXISTS (
    SELECT FROM incoming i LEFT JOIN public.questions q USING (id)
    WHERE NOT (i.document IS JSON OBJECT WITH UNIQUE KEYS) OR q.id IS NULL
       OR (q.subject, q.question_type, q.stem, q.options, q.answer_keys, q.images)
          IS DISTINCT FROM (i.subject, i.question_type, i.stem, i.options, i.answer_keys, i.images)
) AS verified, jsonb_build_object(
    'checked_questions', (SELECT count(*) FROM incoming),
    'database_questions', (SELECT count(*) FROM public.questions),
    'active_questions', (SELECT count(*) FROM public.questions WHERE is_active),
    'images', (SELECT coalesce(sum(cardinality(images)), 0) FROM incoming),
    'image_bytes', (SELECT coalesce(sum(octet_length(image)), 0) FROM incoming CROSS JOIN LATERAL unnest(images) image)
) AS operation_details
\gset
\unset expected
\if :verified
\else
    DO $$ BEGIN RAISE EXCEPTION 'Duplicate JSON key, missing question or differing content/image bytes'; END $$;
\endif
COMMIT;
\set operation verify
\ir log_operation.sql
