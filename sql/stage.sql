-- 仅在本次数据库连接中暂存输入。jq 在 psql 客户端流式读取各个 JSON 文件。
CREATE TEMP TABLE incoming (kind text NOT NULL, payload jsonb NOT NULL);
\copy incoming FROM PROGRAM 'jq -ner --stream --arg kind raw -f sql/rows.jq read-only/测试版/train.json read-only/测试版/dev.json read-only/测试版/test.json' CSV
\copy incoming FROM PROGRAM 'jq -ner --stream --arg kind mt5 -f sql/rows.jq read-only/mT5微调数据/train.json read-only/mT5微调数据/dev.json read-only/mT5微调数据/test.json' CSV
\copy incoming FROM PROGRAM 'jq -ner --stream --arg kind keys -f sql/rows.jq read-only/mT5微调数据/评分键/train.json read-only/mT5微调数据/评分键/dev.json read-only/mT5微调数据/评分键/test.json' CSV
\copy incoming FROM PROGRAM 'jq -ner --stream --arg kind review -f sql/rows.jq read-only/mT5微调数据/复核清单.json' CSV
