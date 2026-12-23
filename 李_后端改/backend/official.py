"""本班普通模型正式评测。只使用评测前冻结的评分键，离线核验不访问模型或数据库。"""
from collections import Counter
from pathlib import Path
import argparse
import hashlib
import json
from backend import mixed, submission
from backend.models import Question

TEST_HASH = "2f4ce7adb5cd20223ae5393cfc956346138d31f3c63bda1551b55ce45f35988f"
EXPECTED = {"单选题": 9587, "多选题": 147, "填空题": 266}
COUNT = sum(EXPECTED.values())
ERRORS = ("missing_prediction", "not_attempted", "request_failed", "parse_error", "invalid_format")


def digest(data):
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def test_ids():
    ids = Path(__file__).with_name("正式测试集10000题ID.txt").read_text(encoding="utf8").splitlines()
    if len(set(ids)) != 10000 or digest(sorted(ids)) != TEST_HASH:
        raise ValueError("测试 ID 清单与班级冻结版本不同")
    return set(ids)


def check_paper(paper):
    if {q["id"] for q in paper} != test_ids() or Counter(q["qtype"] for q in paper) != EXPECTED:
        raise ValueError("须使用本班普通模型的完整 test 分区，检查题号、数量和题型")
    for raw in paper:
        q = Question(**raw)
        if not q.subject or not q.school_stage or not q.is_answerable:
            raise ValueError(f"{q.id} 缺少学科、学段、题目内容或可用评分键")


def check_run(run):
    if (not run.get("benchmark") or not run.get("strict") or not run.get("letter_only")
            or run.get("model_id") == "mock" or run.get("_provider") in ("local", "mock")
            or not run.get("model_version") or not run.get("protocol_id")
            or (run.get("dataset") or {}).get("split") != "test"
            or run.get("option_order") != "original" or run.get("total") != COUNT):
        raise ValueError("请使用真实模型、原始选项顺序及完整 test 分区的正式任务")
    check_paper(run["_questions"])
    if digest(run["_questions"]) != run.get("paper_id"):
        raise ValueError("试卷内容或评分键与冻结快照不一致")


def rescore(q, values):
    if not isinstance(values, list) or not values or not all(isinstance(v,str) and v.strip() for v in values):
        raise ValueError(f"{q.id} 有效预测须为非空字符串数组")
    if q.qtype == "填空题":
        if len(values) != len(q.accepted):
            raise ValueError(f"{q.id} 填空数量不符")
        return mixed.matches(q, json.dumps(values))
    if not set(values) <= q.options.keys() or (q.qtype == "单选题" and len(values) != 1):
        raise ValueError(f"{q.id} 选项格式不符")
    return set(values) == set(q.answer)


def export(snapshot):
    run = snapshot["run"]
    check_run(run)
    if run["status"] != "succeeded":
        raise ValueError("任务未结束或中途终止，请先恢复任务")
    doc = submission.build(snapshot)
    for raw, row in zip(run["_questions"], doc["predictions"]):
        if row["score"] is not None and rescore(Question(**raw), row["prediction"]) != row["score"]:
            raise ValueError(f"{row['id']} 与冻结评分键不一致")
    doc["config"].update(test_id_hash=TEST_HASH, frozen_at=run["dataset"].get("frozen_at"))
    return doc


def audit(doc, paper):
    """对外部 test 答卷独立重建计数，拒绝无效题号、错误分母与擅自改分。"""
    check_paper(paper)
    if doc.get("split") != "test" or not all(doc.get(k) for k in ("model_id","model_version","run_id","config")):
        raise ValueError("答卷缺少模型、版本、轮次、配置或 test 标记")
    if doc["config"].get("paper_id") != digest(paper):
        raise ValueError("答卷与评分试卷的内容、顺序或版本不同")
    qs = {x["id"]:Question(**x) for x in paper}
    pp = doc["predictions"]
    if len(pp) != len(qs) or {x["id"] for x in pp} != set(qs):
        raise ValueError("答卷题号缺失、重复或越界")
    items = []
    for r in pp:
        q = qs[r["id"]]
        score, values, reason = r["score"], r["prediction"], r["loss_reason"]
        item = dict(question_id=q.id, is_correct=None)
        if score is None:
            if values is not None or reason not in ERRORS:
                raise ValueError(f"{q.id} 异常字段错误")
            if reason == "not_attempted":
                continue
            item["error_type"] = {"missing_prediction":"empty","request_failed":"api_error"}.get(reason,"invalid_format")
            if reason == "parse_error":
                item["parse_rule"] = reason
        else:
            if type(score) is not int or score != rescore(q, values):
                raise ValueError(f"{q.id} 评分不一致")
            allowed = {None} if score else {"incorrect"}
            if not score and q.qtype == "多选题":
                miss, extra = set(q.answer)-set(values), set(values)-set(q.answer)
                allowed.add("missing_and_extra_options" if miss and extra else "missing_options" if miss else "extra_options")
            if reason not in allowed:
                raise ValueError(f"{q.id} 失分原因错误")
            item.update(is_correct=bool(score), pred=json.dumps(values) if q.qtype=="填空题" else "".join(values))
        items.append(item)
    run = dict(_questions=paper, total=len(paper), model_id=doc["model_id"], run_id=doc["run_id"])
    expected = submission.build(dict(run=run,items=items))["summary"]
    given = dict(doc["summary"])
    given["anomaly_by_reason"] = {**dict.fromkeys(ERRORS,0), **given["anomaly_by_reason"]}
    for field,value in expected.items():
        if given.get(field) != value:
            raise ValueError(f"汇总与逐题记录不符：{field}")
    return expected


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description="只读复核本项目导出的正式 JSON")
    parser.add_argument("paper",type=Path,help="本地评分用 .paper 试卷快照")
    parser.add_argument("folder",type=Path,help="仅含正式测试答卷的目录")
    args=parser.parse_args()
    ids=test_ids()
    paper=[x for x in json.loads(args.paper.read_bytes())["_questions"] if x["id"] in ids]
    files=sorted(args.folder.glob("Predictions_*.json"))
    if not files:
        parser.error("未发现正式答卷")
    for path in files:
        summary=audit(json.loads(path.read_text(encoding="utf8")),paper)
        print(path.name, "有效",summary["valid"],"主成绩",summary["macro_by_type"])
