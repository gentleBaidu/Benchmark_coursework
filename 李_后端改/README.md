# 李秉航｜文字题库评测后端

本目录包含正式评测服务、自动判分、断点恢复、接口测试及后端阶段论文。模型运行与成绩分析另见模型评测包。数据库服务需自行在本地配置，离线自检无需数据库或真实模型。

## 启动与交接

Windows 上建议使用 Python 3.12。当前项目的启动文件能复用上级目录的后端虚拟环境。转发到其他电脑后，先解压并在本目录打开 PowerShell 安装依赖。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
```

| 入口 | 用途 |
|---|---|
| 1_离线演示.cmd | 内置示例题与模拟客户端，独立存储，不能导出正式成绩 |
| 2_后端自检.cmd | 本地单元与接口测试，无需校园网和真实模型 |
| 3_开发集服务.cmd | 仅从 dev 读取题目，供调试提示词、输出格式与评分程序 |
| 4_正式测试服务.cmd | 加载 test 配置，使用正式接口创建任务才会推理 |

一次启动一种模式。启动后访问 [接口文档](http://127.0.0.1:8000/docs) 和 [健康检查](http://127.0.0.1:8000/api/health)。这是后端服务，原有四轮可视化程序独立保留。切换模式先在服务窗口按 Ctrl+C 停止。

开发和正式模式需要能访问班级 PostgreSQL。将 `backend/.env.example` 复制为 `backend/.env`，填写 BENCHMARK_DB_HOST 与 BENCHMARK_APP_PASSWORD。默认用户 benchmark_app，端口 5432，数据库 educational_llm_benchmark。仅通过只读连接读取 dataset.questions 和 dataset.scoring_keys。任务存放在 `backend/数据/任务`。试卷快照和逐题日志包含评分信息，不能作为模型输入或公开提交。仅在本机运行，建议设置 BENCHMARK_API_TOKEN 并在请求头携带 X-API-Token。

服务默认加载 `backend/models.ollama.json`，其中列出四个 Qwen3.5、MiniCPM4 和 Granite。请先启动 Ollama，确认 /v1/models 中存在对应标签。包内不下载或启动模型。历史 Granite 独立程序使用 /api/chat 并约束填空 JSON，本服务统一走 /v1/chat/completions，新运行应按独立批次记录，不能拼接为旧轮次。backend/models.json 是通用注册表示例和回归测试基准。

## 正式流程

1. 训练数据仅用于训练，开发集用于调试。开发模式可在 /docs 调用 POST /api/runs，示例请求体为 `{"model_id":"granite3.3-8b","subject":"all","sample_size":10,"strict":true}`。不要用 test 标签、答案或成绩调参。
2. 确认课程组评分键、模型权重、提示词和推理参数后冻结版本，切换到正式服务。检查 GET /api/health 和 GET /api/models。正式接口在入队前验证题号、题型、真实模型、严格模式、原序和试卷快照，拒绝演示、开发集及抽样任务。服务不会在启动时自动开测。
3. 在 /docs 调用下表的正式创建接口。此操作会真实请求 10,000 题。每个模型每轮单独创建任务。启动后保留返回的 run_id。
4. 等任务状态为 succeeded，再从正式导出接口保存原始 UTF-8 文件。不同轮次不覆盖，模型配置以答卷 config 为准。任务创建时冻结试卷和提示词协议，模型服务端的权重版本由部署者同步固定。

| 方法与路径 | 用途 |
|---|---|
| POST /api/official/runs?model_id=granite3.3-8b | 创建一个完整正式任务，温度 0、种子 42、并发 1、关闭思考请求，实际服务参数见配置 |
| GET /api/runs/{run_id} | 查询运行状态与进度 |
| GET /api/official/runs/{run_id}/predictions | 校验后下载 Predictions_模型标识_轮次标识.json，包含 summary、predictions 和 review |
| GET /api/runs/{run_id}/predictions | 通用逐轮导出，供开发或补测留档，不能替代正式范围核验 |
| GET /api/comparisons/common-valid?run_id=任务一&run_id=任务二 | 同一冻结试卷按共同有效题比较，返回样本量、各轮缺失量和可比准确率 |

## 成绩从哪里读取

正式主成绩取 **summary.macro_by_type**，即单选准确率、多选完全匹配率、填空规范化完全匹配率的等权平均。总体准确率取 **summary.accuracy**，分母为有效作答数。首页任务监控及旧版 report 中按全部题目计算的 accuracy 仅反映运行进度，不能抄作正式成绩。对比任务要另附共同有效样本量与各轮缺失量。包中未生成六模型横向对比。

| 逻辑 | 代码与核验内容 |
|---|---|
| 取题与冻结 | bank.py、runner.py、official.py。校验班级固定题号及 9,587 / 147 / 266 三种题型数。普通模型不使用 mT5 的 9,996 题范围 |
| 盲测调用 | evaluator.py、model_client.py。真实客户端收到题干、选项或空数及作答格式，不把评分答案拼入请求。演示 Mock 只能用于联调 |
| 判分 | mixed.py、evaluator.py。单选仅接受一个选项键，多选按集合完全一致，填空按空位顺序逐空匹配，去除首尾空白并统一全半角。各空均匹配才得分 |
| 异常 | submission.py。漏答、未尝试、请求失败、无法解析、格式错误分开统计，异常记 null，答错记 0，正确记 1。重试按该题最终记录计一次 |
| 汇总 | submission.py。每种题型列出应测、已尝试、有效、正确、错误、异常及得分率。另含覆盖率、异常率、学科与学段分组。某类无有效作答时该类得分率及宏平均为 null |
| 正式导出 | official.py、api.py。验证试卷版本、逐题得分和完整范围，拒绝未完成任务。每个应测 ID 保留一行，含未尝试题 |

数学等价、容差与单位仅按课程组预先确定的允许答案执行。当前按 accepted_per_blank 白名单精确匹配，不自行补充代数等价或推断数值容差。若教师另发连续容差等无法用现有评分键表示的规则，需先统一更新评分器并在开发集验证。缺少独立评分键但有原题答案时暂按原答案顺序判分，标入 review，本班原快照有 4 道。无可用答案时拒绝不完整试卷。争议题另交 ID 和理由，等待课程组统一处理。

## 已有答卷离线复核

在本项目内，使用与答卷对应的原始评分快照和仅含 test 文件的文件夹。以下命令不会调用模型或连接数据库。其他电脑请自行指定本地受控路径。

```powershell
python -X utf8 -B -m backend.official "..\五模型全量结果\批次_20261222_015228\任务\r_20261222_015231_0313b4c031ea17a0.paper" "..\模型测试数据\李\李秉航_六模型评测材料\01_正式答卷"
```

本命令面向本项目导出的 JSON，按冻结 ID 提取评分卷，再核对答卷 ID、模型版本字段、各题得分、异常、各维度统计及宏平均。它不能从最终文件证明历史实验是否在正式运行前冻结配置，或是否存在其他调参行为。
