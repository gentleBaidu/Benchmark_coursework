"""独立课程提交格式，不修改 stats.overall 或原模型排名。"""
import json
from collections import Counter, defaultdict
from backend.models import QTYPE_CN

TYPES = {v: k for k, v in QTYPE_CN.items()}


def rate(a, b):
    return round(a / b, 6) if b else None


def summary(counts):
    n = sum(counts.values())
    valid = counts["correct"] + counts["incorrect"]
    return dict(expected=n, attempted=n-counts["not_attempted"], valid=valid,
                correct=counts["correct"], incorrect=counts["incorrect"], anomalies=n-valid,
                coverage=rate(valid, n), anomaly_rate=rate(n-valid, n),
                accuracy=rate(counts["correct"], valid))


def prediction(q, item):
    pred = None
    score = None
    if item is None:
        reason = "not_attempted"
    elif item.get("is_correct") is not None:
        score = int(item["is_correct"])
        reason = None if score else "incorrect"
        pred = json.loads(item["pred"]) if q.get("qtype") == "填空题" else list(item["pred"])
    elif item.get("error_type") == "api_error":
        reason = "request_failed"
    elif item.get("parse_rule") == "parse_error":
        reason = "parse_error"
    elif item.get("error_type") == "empty":
        reason = "missing_prediction"
    else:
        reason = "invalid_format"
    return dict(id=q["id"], prediction=pred, score=score, loss_reason=reason)


def build(snapshot):
    run = snapshot["run"]
    paper = run.get("_questions") or []
    items = {r["question_id"]: r for r in snapshot["items"]}
    ids = {q["id"] for q in paper}
    if (len(ids) != len(paper) or len(paper) != run["total"] or
            len(items) != len(snapshot["items"]) or not items.keys() <= ids):
        raise ValueError("题号重复或试卷快照不完整")
    totals = Counter()
    groups = {"by_type": {k: Counter() for k in QTYPE_CN},
              "by_subject": defaultdict(Counter), "by_stage": defaultdict(Counter)}
    predictions, review = [], []
    for q in paper:
        row = prediction(q, items.get(q["id"]))
        predictions.append(row)
        key = row["loss_reason"] or "correct"
        totals[key] += 1
        groups["by_type"][TYPES[q.get("qtype") or "单选题"]][key] += 1
        groups["by_subject"][q["subject"]][key] += 1
        groups["by_stage"][q.get("school_stage") or "未标注"][key] += 1
        if q.get("review"):
            review.append(dict(id=q["id"], reason="缺少独立评分键，暂按原题答案顺序判分"))
    result = summary(totals)
    for k, counts in groups.items():
        result[k] = {label: summary(c) for label, c in counts.items()}
    types = list(result["by_type"].values())
    result["macro_by_type"] = (round(sum(t["correct"]/t["valid"] for t in types)/3, 6)
                               if all(t["valid"] for t in types) else None)
    result["anomaly_by_reason"] = {k: totals[k] for k in (
        "missing_prediction", "not_attempted", "request_failed", "parse_error", "invalid_format")}
    config = {k: run.get(k) for k in (
        "prompt_version", "grading_version", "protocol_id", "paper_id", "temperature",
        "max_tokens", "thinking", "effective_thinking", "seed", "strict", "letter_only",
        "concurrency", "option_order", "subject_code", "sample_size", "status")}
    return dict(model_id=run["model_id"], model_version=run.get("model_version"),
                run_id=run["run_id"], split=(run.get("dataset") or {}).get("split") or "unspecified",
                config=config, summary=result, predictions=predictions,
                review=review)


def common(store, run_ids):
    runs = {}
    paper_id = None
    for rid in run_ids:
        snapshot = store.get_snapshot(rid)
        if not snapshot:
            raise KeyError(rid)
        run = snapshot["run"]
        if not run.get("paper_id") or (paper_id and run["paper_id"] != paper_id):
            raise ValueError("请使用同一份冻结试卷")
        paper_id = run["paper_id"]
        runs[rid] = {r["question_id"]: r["is_correct"] for r in snapshot["items"]
                     if r.get("is_correct") is not None}
    if len(runs) < 2:
        raise ValueError("至少需要两个不同的任务")
    shared = set.intersection(*(set(r) for r in runs.values()))
    return dict(n_common=len(shared), runs=[
        dict(run_id=rid, missing=run["total"]-len(values),
             accuracy=rate(sum(values[q] for q in shared), len(shared)))
        for rid, values in runs.items()])

