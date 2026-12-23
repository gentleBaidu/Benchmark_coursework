"""统一题库。只读。取题范围由环境变量 BENCHMARK_EVAL_SPLIT 决定：train / dev / test（默认）或 all（全部 21,000 题）。

正式评测按课程要求只取 test 分区，保留缺少独立评分键的填空题并标记复核；all 用于把整个题库都跑一遍。"""
import json
import os
from backend.models import Question, QTYPE_CN, SUBJECT_CN

NAMES = {**SUBJECT_CN, "politics": "道德与法治"}
CODES = {v: k for k, v in NAMES.items()}
SPLITS = ("train", "dev", "test", "all")
# 课程要求：正式评测在测试集上进行；开发集只用于调试提示词和参数。all = 训练、开发、测试三个分区全部。
SPLIT = (os.getenv("BENCHMARK_EVAL_SPLIT", "test").strip().lower() or "test")
if SPLIT not in SPLITS:
    raise ValueError(f"BENCHMARK_EVAL_SPLIT 只能是 {SPLITS}，当前为 {SPLIT!r}")
# 普通模型保留所有题号。独立评分键缺失时按原题答案暂判，另列待复核题。
_ALL = SPLIT == "all"
_SCOPE_SQL = " WHERE 1=1" if _ALL else " WHERE q.split = %s"
_PARAMS = [] if _ALL else [SPLIT]
_FROM_SQL = """FROM dataset.questions q LEFT JOIN dataset.scoring_keys s ON s.id=q.id"""


def counts_by_subject(conn):
    groups = {}
    sql = ("SELECT q.subject, q.question_type, count(*) AS n " + _FROM_SQL + _SCOPE_SQL +
           " GROUP BY 1,2 ORDER BY 1,2")
    for row in conn.execute(sql, list(_PARAMS)):
        groups.setdefault(row["subject"], {})[row["question_type"]] = row["n"]
    return [dict(name=name, code=CODES.get(name, name), total=sum(types.values()),
                 answerable=sum(types.values()), excluded=0, difficulties=[], by_type=types)
            for name, types in groups.items()]


def load(conn, subject=None, limit=0):
    sql = """
        SELECT q.id, q.subject, q.question_type, q.question, q.choices, q.answers,
               q.school_stage, q.grade, s.canonical_prediction, s.accepted_per_blank
        """ + _FROM_SQL + _SCOPE_SQL
    params = list(_PARAMS)
    if subject and subject != "all":
        sql += " AND q.subject=%s"
        params.append(NAMES.get(subject, subject))
    sql += " ORDER BY q.id"
    if limit:
        sql += " LIMIT %s"
        params.append(limit)
    result = []
    for row in conn.execute(sql, params):
        kind = row["question_type"]
        accepted = []
        review = False
        keys = row["canonical_prediction"] or row["answers"]
        if kind == "fill_blank":
            review = not row["accepted_per_blank"]
            accepted = row["accepted_per_blank"] or [[a] for a in keys]
            answer = json.dumps(keys, ensure_ascii=False)
        else:
            answer = "".join(sorted(set(keys)))
        q = Question(id=str(row["id"]), subject=row["subject"],
                     subject_code=CODES.get(row["subject"], row["subject"]),
                     stem=row["question"], options=row["choices"] or {}, answer=answer,
                     qtype=QTYPE_CN[kind], school_stage=row["school_stage"], grade=row["grade"],
                     accepted=accepted, review=review)
        if not q.is_answerable:
            raise ValueError(f"题目或评分键不完整：{q.id}")
        result.append(q)
    return result
