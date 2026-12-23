# 教育大模型评测数据库

PostgreSQL 数据库 `educational_llm_benchmark` 用于管理原始题库、mT5 微调数据、评分键、模型配置和评测结果。

## 数据库概况

原始题库共 **21,000 道文字题**，覆盖初中和高中两个学段，涉及数学、英语、物理、化学、生物、历史、地理、道德与法治 8 门学科。

| 学段 | 单选题 | 多选题 | 填空题 | 合计 |
| --- | ---: | ---: | ---: | ---: |
| 初中 | 7,475 | 48 | 317 | 7,840 |
| 高中 | 12,687 | 241 | 232 | 13,160 |
| 合计 | 20,162 | 289 | 549 | 21,000 |

数据库分为 **3 个模式、6 张业务表**。使用仓库中的数据初始化空库后，只有 `dataset` 中的三张表含有数据。

- `dataset` 保存全部原题。其中 5 道题暂缓复核，其余 20,995 道题各有一条 mT5 数据和一条评分键，可按原题 `id` 关联。
- `model` 保存模型配置。同一个模型可以参与多轮评测，每轮单独记录模型版本和运行参数。
- `evaluation` 分别保存评测任务和逐题结果。通过任务可查看整轮成绩，通过逐题结果可追溯原题、模型输出和失分原因。

## 连接与账户权限

按需在 `~/.pg_service.conf` 中配置对应的连接服务。服务名使用连字符，数据库角色名使用下划线。

| 数据库角色 | 连接命令 | 用途 |
| --- | --- | --- |
| `benchmark_admin` | `psql -X -d service=benchmark-admin` | 管理表结构和权限、导入数据 |
| `benchmark_app` | `psql -X -d service=benchmark-app` | 训练、推理、评分和结果分析 |

如果已收到单独分发的应用账户配置文件 `pg_service.conf`，可在文件所在目录运行以下命令连接，无需覆盖本机配置。**配置文件含明文密码，请勿公开或提交到版本库。**

```sh
PGSERVICEFILE="$PWD/pg_service.conf" psql -X -d service=benchmark-app
```

两个账户均无 PostgreSQL 超级用户权限。`benchmark_admin` 拥有数据库、三个业务模式和六张业务表，可修改表结构和分配权限。

| 表 | 存储内容 | `benchmark_admin` | `benchmark_app` |
| --- | --- | --- | --- |
| `dataset.questions` | 学段、年级、学科、题型、题干、选项和原始答案 | 全部权限 | 全表只读 |
| `dataset.mt5_data` | 提示词 `prompt`、训练标签 `target` 和填空数量 | 全部权限 | 全表只读 |
| `dataset.scoring_keys` | 规范答案、各空可接受的答案和归一化说明 | 全部权限 | 全表只读 |
| `model.models` | 模型标识、提供方、调用地址、默认参数和启用状态 | 全部权限 | 增删改查 |
| `evaluation.runs` | 每轮评测的模型版本、题目列表、运行参数、进度和汇总指标 | 全部权限 | 增删改查 |
| `evaluation.results` | 逐题提示词、模型输出、预测答案、得分、失分原因和调用统计 | 全部权限 | 增删改查 |

`benchmark_app` 在业务模式和现有自增序列上有 `USAGE` 权限。增删改查包括 `INSERT`、`DELETE`、`UPDATE`、`SELECT`。该账户不能在业务模式中建表、修改表结构、删除表或执行 `TRUNCATE`。

## 数据集与评测

三张数据集表各自以原题 `id` 为主键，彼此不设外键。用 `split` 区分训练集、开发集和测试集。题型包括单选、多选和填空。

| 划分 | 原始题目 | mT5 数据 | 评分键 | 暂缓复核 |
| --- | ---: | ---: | ---: | ---: |
| `train` | 10,000 | 9,999 | 9,999 | 1 |
| `dev` | 1,000 | 1,000 | 1,000 | 0 |
| `test` | 10,000 | 9,996 | 9,996 | 4 |
| 合计 | 21,000 | 20,995 | 20,995 | 5 |

**盲测使用 9,996 道可用测试题。** 暂缓复核的 5 道题只保留在原始题库中。测试集的 `target` 全部为 `NULL`，但应用账户可以读取原始答案和评分键。推理程序只将 `prompt` 输入模型，保留 `id` 供评分时关联。

```sql
SELECT id, prompt
FROM dataset.mt5_data
WHERE split = 'test'
ORDER BY id;
```

创建评测任务时，`evaluation.runs.model_id` 引用已启用的模型，`question_ids` 固定本轮题目及顺序。每条结果通过 `run_id` 和 `question_id` 关联任务和原题，同一轮每题最多一条结果。删除任务会级联删除该轮结果。

## 项目文件

| 文件 | 职责 |
| --- | --- |
| [sql/init.sql](sql/init.sql) | 初始化入口。核对数据库和账户，依次执行暂存、建表授权和导入 |
| [sql/stage.sql](sql/stage.sql) | 通过 `psql` 的 `\copy` 将输入写入当前连接的临时表 `incoming` |
| [sql/rows.jq](sql/rows.jq) | 流式解析 JSON 数组，按文件名补齐 `split`，逐条输出 CSV |
| [sql/schema.sql](sql/schema.sql) | 按依赖顺序创建三个模式及其对象，最后执行授权 |
| [sql/schema/dataset.sql](sql/schema/dataset.sql) | 定义题库、微调数据和评分键的表、约束及索引 |
| [sql/schema/model.sql](sql/schema/model.sql) | 定义模型配置表和调用参数约束 |
| [sql/schema/evaluation.sql](sql/schema/evaluation.sql) | 定义任务表、结果表及校验题目归属的函数和触发器 |
| [sql/grants.sql](sql/grants.sql) | 集中设置应用账户的模式、表和序列权限 |
| [sql/import.sql](sql/import.sql) | 从临时表写入三张数据集表，按划分汇总行数和不一致记录数 |

原始题目来自 [测试版](read-only/测试版/)，微调数据来自 [mT5微调数据](read-only/mT5微调数据/)，评分标准来自 [评分键](read-only/mT5微调数据/评分键/)。三个目录各含 `train.json`、`dev.json` 和 `test.json`。导入时还会读取[复核清单](read-only/mT5微调数据/复核清单.json)，用于核对暂缓题目。

## 初始化空库

**仅在新建的空库中执行一次。** 脚本假定数据库、两个角色及管理员连接服务已配置。客户端需安装 `psql` 和 `jq`，并能读取上述源文件。请在项目根目录运行以下命令。

```sh
psql -X -d service=benchmark-admin -f sql/init.sql
```

暂存和导入共用同一连接，请通过入口脚本执行。正常完成后，各划分的数量应与上表一致，`mismatches` 应为 0。脚本遇到 SQL 错误会停止，已执行成功的语句可能已提交，重试前请先确认库中已有的对象和数据。
