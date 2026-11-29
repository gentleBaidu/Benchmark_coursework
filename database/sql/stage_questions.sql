-- Run from the repository root. COPY PROGRAM runs on the psql client, not the server.
CREATE TEMP TABLE import_documents (
    document text NOT NULL CHECK (document IS JSON OBJECT WITH UNIQUE KEYS),
    image_contents jsonb NOT NULL CHECK (jsonb_typeof(image_contents) = 'array')
) ON COMMIT DROP;
\copy pg_temp.import_documents FROM PROGRAM 'bash database/scripts/prepare-import.sh' WITH (FORMAT csv)
CREATE TEMP TABLE incoming_questions (LIKE public.questions INCLUDING ALL) ON COMMIT DROP;
INSERT INTO pg_temp.incoming_questions
    (id, subject, question_type, stem, options, answer_keys, images, is_active)
SELECT doc ->> 'id', doc ->> 'subject', doc ->> 'question_type', doc ->> 'stem', doc -> 'options',
       ARRAY(SELECT value FROM jsonb_array_elements_text(doc -> 'answer_keys') WITH ORDINALITY AS a(value, pos) ORDER BY pos),
       ARRAY(SELECT decode(value, 'base64') FROM jsonb_array_elements_text(image_contents) WITH ORDINALITY AS a(value, pos) ORDER BY pos),
       (doc ->> 'is_active')::boolean
FROM (SELECT document::jsonb AS doc, image_contents FROM pg_temp.import_documents) AS source;
DROP TABLE pg_temp.import_documents;
