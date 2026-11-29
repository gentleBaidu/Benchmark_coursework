-- Used both before and after migration; only the preflight allows missing tables.
\if :{?allow_missing}
\else
    \set allow_missing false
\endif
WITH expected(name, columns, types) AS (VALUES
 ('questions', 'id,subject,question_type,stem,options,answer_keys,images,is_active',
  'text,text,text,text,jsonb,_text,_bytea,bool'),
 ('models', 'id,code,name,provider,api_base,model_name,params,is_local,enabled,created_at',
  'int8,text,text,text,text,text,jsonb,bool,bool,timestamptz'),
 ('eval_runs', 'id,model_id,subject,sample_size,question_ids,prompt_version,params,status,progress_total,progress_done,correct_count,invalid_count,api_error_count,accuracy,total_tokens_in,total_tokens_out,avg_latency_ms,error_msg,created_at,started_at,finished_at',
  'text,int8,text,int4,_text,text,jsonb,text,int4,int4,int4,int4,int4,numeric,int8,int8,int4,text,timestamptz,timestamptz,timestamptz'),
 ('eval_results', 'id,run_id,question_id,prompt_text,raw_output,parsed_answer,is_correct,error_type,error_msg,latency_ms,tokens_in,tokens_out,created_at',
  'int8,text,text,text,text,_text,bool,text,text,int4,int4,int4,timestamptz')
), actual AS (
 SELECT c.relname AS name, c.relkind, pg_get_userbyid(c.relowner) AS owner,
        string_agg(a.attname, ',' ORDER BY a.attnum) AS columns,
        string_agg(t.typname, ',' ORDER BY a.attnum) AS types
 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
 JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
 JOIN pg_type t ON t.oid = a.atttypid
 WHERE n.nspname = 'public' GROUP BY c.oid, c.relname, c.relkind, c.relowner
)
SELECT current_database() = 'educational_llm_benchmark'
 AND (SELECT pg_get_userbyid(datdba) = 'admin' FROM pg_database WHERE datname = current_database())
 AND bool_and(CASE WHEN a.name IS NULL THEN :'allow_missing'::boolean
                  ELSE a.relkind = 'r' AND a.owner = 'admin' AND a.columns = e.columns AND a.types = e.types END)
 AS schema_ok
FROM expected e LEFT JOIN actual a USING (name)
\gset
\if :schema_ok
\else
    DO $$ BEGIN RAISE EXCEPTION 'Database name, owner or table schema differs from the project schema'; END $$;
\endif
