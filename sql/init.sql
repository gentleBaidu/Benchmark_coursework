-- 在项目根目录对空库执行一次
-- psql -X -d service=benchmark-admin -f sql/init.sql
\set ON_ERROR_STOP on
SET lock_timeout = '5s';
SET search_path = pg_catalog, pg_temp;
DO $$
BEGIN
    IF current_database() <> 'educational_llm_benchmark' OR current_user <> 'benchmark_admin' THEN
        RAISE EXCEPTION 'Wrong database or owner';
    END IF;
END $$;

-- 先读取源文件，再建表并导入。三个步骤共用同一条数据库连接。
\ir stage.sql
\ir schema.sql
\ir import.sql
