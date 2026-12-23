-- 应用可读取全部数据集字段，推理时由程序隔离标准答案和评分键。
GRANT USAGE ON SCHEMA dataset, model, evaluation TO benchmark_app;
GRANT SELECT ON dataset.questions, dataset.mt5_data, dataset.scoring_keys TO benchmark_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON model.models, evaluation.runs, evaluation.results TO benchmark_app;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA model, evaluation TO benchmark_app;
