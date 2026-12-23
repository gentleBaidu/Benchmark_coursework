CREATE SCHEMA dataset;

CREATE TABLE dataset.questions (
    id text PRIMARY KEY,
    split text NOT NULL CHECK (split IN ('train', 'dev', 'test')),
    school_stage text NOT NULL,
    grade smallint,
    subject text NOT NULL,
    question_type text NOT NULL CHECK (question_type IN ('single_choice', 'multiple_choice', 'fill_blank')),
    question text NOT NULL,
    choices jsonb NOT NULL CHECK (jsonb_typeof(choices) = 'object'),
    answers text[] NOT NULL,
    answer_text text[] NOT NULL
);
CREATE INDEX questions_split_subject_type ON dataset.questions (split, subject, question_type);

CREATE TABLE dataset.mt5_data (
    id text PRIMARY KEY,
    split text NOT NULL CHECK (split IN ('train', 'dev', 'test')),
    question_type text NOT NULL CHECK (question_type IN ('single_choice', 'multiple_choice', 'fill_blank')),
    prompt text NOT NULL,
    target text,
    blank_count smallint CHECK (blank_count > 0),
    CHECK ((split = 'test') = (target IS NULL)),
    CHECK ((question_type = 'fill_blank') = (blank_count IS NOT NULL))
);
CREATE INDEX mt5_split_type ON dataset.mt5_data (split, question_type);

CREATE TABLE dataset.scoring_keys (
    id text PRIMARY KEY,
    split text NOT NULL CHECK (split IN ('train', 'dev', 'test')),
    question_type text NOT NULL CHECK (question_type IN ('single_choice', 'multiple_choice', 'fill_blank')),
    canonical_prediction text[] NOT NULL CHECK (cardinality(canonical_prediction) > 0),
    accepted_per_blank jsonb,
    normalization_notes text[],
    CHECK ((question_type = 'fill_blank') = (accepted_per_blank IS NOT NULL)),
    CHECK (jsonb_array_length(accepted_per_blank) = cardinality(canonical_prediction))
);
CREATE INDEX scoring_split_type ON dataset.scoring_keys (split, question_type);
