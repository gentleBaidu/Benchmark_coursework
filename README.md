# Educational LLM Benchmark

本项目整理历史、政治和地理选择题，并使用 PostgreSQL 保存题库、模型配置、评测任务和逐题结果。

## 数据库现状

以下是 2026-11-13 通过本机 `psql` 只读查询取得的状态。服务端为 **PostgreSQL 18.6**，地址为 `127.0.0.1:5432`，项目库为 `educational_llm_benchmark`。项目库及 `public` 下四张业务表均由 `admin` 所有。

| 表 | 行数 | 内容 |
| --- | ---: | --- |
| `public.questions` | 2,886 | 题目、标准答案、作答图片及启用状态。 |
| `public.models` | 0 | 模型标识、接口配置和默认参数。 |
| `public.eval_runs` | 0 | 评测任务、抽样题目快照、进度和汇总指标。 |
| `public.eval_results` | 0 | 逐题模型输出、解析答案、判分、错误和用量。 |

| 学科 | 题目数 | 已启用 | 多选题 | 图片题 | 图片数 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 历史 `history` | 1,158 | 1,158 | 0 | 0 | 0 |
| 政治 `politics` | 1,126 | 1,126 | 0 | 0 | 0 |
| 地理 `geography` | 602 | 602 | 6 | 52 | 67 |
| 合计 | 2,886 | 2,886 | 6 | 52 | 67 |

题目表的八个字段是 `id`、`subject`、`question_type`、`stem`、`options`、`answer_keys`、`images` 和 `is_active`。67 张图片共 5,685,033 字节，按题保存为 `images bytea[]`，随题目查询即可取得。

| 账号 | 本机 psql 连接别名 | 权限 |
| --- | --- | --- |
| `postgres` | `postgres`，默认连接维护库 `postgres` | PostgreSQL 集群超级用户，用于初始化与集群管理。 |
| `admin` | `benchmark-admin` | 项目库及业务表所有者，管理项目结构、数据和授权。 |
| `benchmark_app` | `benchmark-app` | 查询题目及图片，对三张评测表执行查询、插入、更新和删除。 |

上表中的业务权限与 `006` 一致。服务器 `pg_hba.conf` 的前六条规则为两个项目账号配置了项目库认证，并拦截其他库及物理复制连接。本机连接别名保存在 `~/.pg_service.conf`。组员连接时使用数据库主机的可达地址、端口 `5432`、项目库名和单独提供的 `benchmark_app` 凭据。

```sh
psql -X service=benchmark-app
psql -X service=benchmark-admin
psql -X 'service=postgres dbname=educational_llm_benchmark'
```

重新导入与题目包全量比对的 SQL 仍引用已删除的 `database/scripts/prepare-import.sh`，这两个入口当前缺少输入准备步骤。

### 评测数据读写

读取新评测的题目时按学科和 `is_active = true` 筛选。模型输入使用题干、选项和图片，标准答案用于判分，多选题按标签集合比较。按题号回查历史结果时也可读取停用题。题目字段及约束见 [001_questions.sql](database/sql/001_questions.sql)。

1. 登记模型，选择已启用的模型创建评测任务。任务保存实际抽中的有序题号、提示词版本和运行参数，开始执行时记录 `running` 与 `started_at`。
2. 在同一事务中先锁定任务行，再以 `(run_id, question_id)` 写入或更新逐题结果，最后刷新汇总并提交。续跑时从题号快照中找出尚无结果的题。汇总 SQL 见 [refresh_run_summary.sql](database/sql/refresh_run_summary.sql)。
3. 结束时同时更新任务状态和 `finished_at`。准确率分母包括空输出和解析失败，扣除接口错误。删除任务会级联删除其结果。评测表字段、状态和外键约束见 [003_evaluation_tables.sql](database/sql/003_evaluation_tables.sql)。

## 项目文件

以下包含本机保留的 `.env` 和 Git 占位文件。

### 项目说明与配置

| 文件 | 作用 |
| --- | --- |
| `README.md` | 项目首页，记录运行中的数据库状态和当前文件清单。 |
| `.gitignore` | 忽略本机凭据、数据库操作日志、Python 虚拟环境和缓存，保留示例环境文件的提交规则。 |
| `database/.env` | 本机保留的数据库连接参数和账号凭据，已被 Git 忽略。`psql service=…` 读取用户目录下的连接配置。 |

### 数据库 SQL

| 文件 | 作用 |
| --- | --- |
| [database/sql/000_create_role.sql](database/sql/000_create_role.sql) | 创建由 psql 变量 `role` 指定的项目登录角色，通过 `\password` 设置密码。 |
| [database/sql/000_create_database.sql](database/sql/000_create_database.sql) | 创建 UTF-8 项目库 `educational_llm_benchmark`，所有者设为 `admin`。 |
| [database/sql/001_questions.sql](database/sql/001_questions.sql) | 定义题目表、选项及答案校验函数、图片数组约束和题目筛选索引。 |
| [database/sql/002_permissions.sql](database/sql/002_permissions.sql) | 保留题目表的早期授权版本，曾允许应用账号插入题目和更新启用状态。 |
| [database/sql/003_evaluation_tables.sql](database/sql/003_evaluation_tables.sql) | 定义模型、任务和逐题结果三张表及其索引、外键和触发器，校验任务题目快照和逐题结果归属。 |
| [database/sql/004_evaluation_permissions.sql](database/sql/004_evaluation_permissions.sql) | 保留评测表的早期授权版本，配置应用账号的查询、插入及指定字段更新权限。 |
| [database/sql/005_backend_permissions.sql](database/sql/005_backend_permissions.sql) | 保留后端权限扩展版本，开放应用账号登记模型及更新任务表。 |
| [database/sql/006_project_permissions.sql](database/sql/006_project_permissions.sql) | 定义当前项目授权策略，撤销题目表原有的列级写权限，并授予应用账号维护评测表所需权限。 |
| [database/sql/check_permissions.sql](database/sql/check_permissions.sql) | 检查项目角色属性、成员关系、题目表的表级与列级权限，以及应用账号的评测表和序列权限。 |
| [database/sql/check_schema.sql](database/sql/check_schema.sql) | 检查项目库名称、所有者和四张业务表的字段名称、类型及顺序，可由迁移入口允许待创建的表缺失。 |
| [database/sql/grant_access.sql](database/sql/grant_access.sql) | 在事务中检查结构并应用 `006` 的项目库授权，完成后写入操作日志。 |
| [database/sql/import_questions.sql](database/sql/import_questions.sql) | 题库导入事务入口，按顺序检查结构、暂存题目、合并到正式表并记录导入数量。 |
| [database/sql/init.sql](database/sql/init.sql) | 从维护库 `postgres` 初始化项目角色和项目库，并用项目连接别名检查所连的数据库和角色。 |
| [database/sql/log_operation.sql](database/sql/log_operation.sql) | 把成功操作的时间、名称、SQL 文件清单摘要和操作详情追加到运行时生成的 `database/logs/operations.jsonl`。 |
| [database/sql/merge_questions.sql](database/sql/merge_questions.sql) | 定义会话内的合并函数，锁定题目表后插入新题，跳过内容相同的题并保留其启用状态，遇到同 ID 内容冲突时中止。 |
| [database/sql/migrate.sql](database/sql/migrate.sql) | 在一个事务中检查并应用题目表、评测表和当前授权 SQL，提交前复查结构。 |
| [database/sql/refresh_run_summary.sql](database/sql/refresh_run_summary.sql) | 按 `run_id` 从逐题结果重算进度、判分、准确率、Token 用量和延迟，供写入结果的事务调用。 |
| [database/sql/refresh_summary.sql](database/sql/refresh_summary.sql) | 独立刷新指定任务的命令行入口，在事务中先锁定任务行，再执行汇总并记录操作。 |
| [database/sql/reload_access.sql](database/sql/reload_access.sql) | 检查服务器 `pg_hba.conf` 的解析结果及项目规则顺序，重载并等待 PostgreSQL 报告新的配置加载时间。 |
| [database/sql/scope_roles.sql](database/sql/scope_roles.sql) | 以超级用户检查项目角色作用域，收回其他数据库的直接授权，并应用项目库内的当前权限。 |
| [database/sql/stage_questions.sql](database/sql/stage_questions.sql) | 建立临时表，接收客户端传入的题目 JSON 和 Base64 图片，检查重复 JSON 键并把图片解码为 `bytea[]`。 |
| [database/sql/verify.sql](database/sql/verify.sql) | 使用只读事务比对题目包与数据库的题目字段及图片字节，同时检查结构和权限。 |

### 题目数据

历史分类副本与主输入重叠。统一题目包汇总三科入选题目，使用 UTF-8 JSONL，每行一题，包含与题目表对应的 8 个必填字段。图片引用相对于 `questions.jsonl` 所在目录，保留原题中的图片顺序。

| 文件 | 作用 |
| --- | --- |
| `questions/data/raw/history/.gitkeep` | 保留历史数据目录的 Git 占位文件。 |
| [questions/data/raw/history/questions.jsonl](questions/data/raw/history/questions.jsonl) | 历史题的唯一主输入，共 1,388 道。 |
| [questions/data/raw/history/usable_text.jsonl](questions/data/raw/history/usable_text.jsonl) | 主文件中原先通过自动检查的 1,140 道纯文本题的分类副本。 |
| [questions/data/raw/history/image_questions.jsonl](questions/data/raw/history/image_questions.jsonl) | 主文件中只有远程图片链接的 192 道题的分类副本。 |
| [questions/data/raw/history/review_questions.jsonl](questions/data/raw/history/review_questions.jsonl) | 主文件中原先标记为待复查的 56 道题的分类副本。 |
| `questions/data/raw/politics/.gitkeep` | 保留政治数据目录的 Git 占位文件。 |
| [questions/data/raw/politics/初中政治_道德与法治_选择题1200题.json](questions/data/raw/politics/%E5%88%9D%E4%B8%AD%E6%94%BF%E6%B2%BB_%E9%81%93%E5%BE%B7%E4%B8%8E%E6%B3%95%E6%B2%BB_%E9%80%89%E6%8B%A9%E9%A2%981200%E9%A2%98.json) | 政治题的主输入，包含 1,200 道题的 JSON 数组。 |
| `questions/data/raw/geography/.gitkeep` | 保留地理数据目录的 Git 占位文件。 |
| [questions/data/raw/geography/questions.jsonl](questions/data/raw/geography/questions.jsonl) | 地理题的主输入，首行是数据集说明，后续 678 行是题目，包含本地图片路径及角色。 |
| [questions/data/processed/questions.jsonl](questions/data/processed/questions.jsonl) | 三科合并后的 2,886 道候选题，每行一题，以相对路径引用作答图片。 |
| [questions/data/processed/questions.schema.json](questions/data/processed/questions.schema.json) | 统一题目包中单条 JSON 记录的 JSON Schema，描述必填字段、类型和基本取值约束。 |

### 地理图片

| 目录 | 用途 |
| --- | --- |
| [questions/data/raw/geography/images/](questions/data/raw/geography/images/) | 147 张原始地理图片，包含题干和解析配图。 |
| [questions/data/processed/images/geography/](questions/data/processed/images/geography/) | 统一题目包引用的 67 张作答图片。 |

任何测试或验证脚本均须先汇报并获得用户明确同意。
