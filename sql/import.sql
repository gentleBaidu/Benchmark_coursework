-- 从 stage.sql 创建的会话临时表中导入数据。
INSERT INTO dataset.questions
SELECT q.* FROM incoming, jsonb_populate_record(NULL::dataset.questions, payload) q WHERE kind = 'raw';
INSERT INTO dataset.mt5_data
SELECT m.* FROM incoming, jsonb_populate_record(NULL::dataset.mt5_data, payload) m WHERE kind = 'mt5';
INSERT INTO dataset.scoring_keys
SELECT k.* FROM incoming, jsonb_populate_record(NULL::dataset.scoring_keys, payload) k WHERE kind = 'keys';

-- 暂缓复核题只计入原题。按原始 ID、划分和题型汇总各表的实际导入数量。
WITH deferred AS (
    SELECT payload->>'id' AS id, payload->>'split' AS split, payload->>'question_type' AS question_type
    FROM incoming WHERE kind = 'review'
)
SELECT split, count(q.id) AS questions, count(m.id) AS mt5, count(k.id) AS scoring_keys,
       count(d.id) AS deferred, count(m.target) AS targets,
       count(*) FILTER (WHERE q.id IS NULL OR (m.id IS NULL) <> (k.id IS NULL)
           OR (d.id IS NULL) = (m.id IS NULL)
           OR (m.target IS NOT NULL AND m.target::jsonb->'prediction' IS DISTINCT FROM to_jsonb(k.canonical_prediction))
           OR m.blank_count <> cardinality(k.canonical_prediction)) AS mismatches
FROM dataset.questions q
FULL JOIN dataset.mt5_data m USING (id, split, question_type)
FULL JOIN dataset.scoring_keys k USING (id, split, question_type)
FULL JOIN deferred d USING (id, split, question_type)
GROUP BY split;
