-- Session-local function, shared by the import entry point and regression tests.
CREATE OR REPLACE FUNCTION pg_temp.merge_questions() RETURNS jsonb
LANGUAGE plpgsql SET search_path = pg_catalog
AS $$
DECLARE inserted_count bigint; existing_count bigint;
BEGIN
    LOCK TABLE public.questions IN SHARE ROW EXCLUSIVE MODE;
    IF EXISTS (
        SELECT FROM pg_temp.incoming_questions i JOIN public.questions q USING (id)
        WHERE (q.subject, q.question_type, q.stem, q.options, q.answer_keys, q.images)
          IS DISTINCT FROM (i.subject, i.question_type, i.stem, i.options, i.answer_keys, i.images)
    ) THEN
        RAISE EXCEPTION 'Existing question content differs; assign a new ID instead of overwriting';
    END IF;
    SELECT count(*) INTO existing_count FROM pg_temp.incoming_questions i JOIN public.questions q USING (id);
    INSERT INTO public.questions (id, subject, question_type, stem, options, answer_keys, images, is_active)
    SELECT i.id, i.subject, i.question_type, i.stem, i.options, i.answer_keys, i.images, i.is_active
    FROM pg_temp.incoming_questions i WHERE NOT EXISTS (SELECT FROM public.questions q WHERE q.id = i.id);
    GET DIAGNOSTICS inserted_count = ROW_COUNT;
    RETURN jsonb_build_object('input', inserted_count + existing_count,
                             'inserted', inserted_count, 'already_present', existing_count);
END $$;
