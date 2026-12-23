"""同一评测阶段按学科核对整卷结果，按题数加权汇总，保留可追溯的任务 ID。"""
import csv
import io
from collections import defaultdict

from backend import coverage, stats, task1


def _aggregate(subjects):
    totals = {}
    for subject in subjects:
        for row in subject["results"]:
            item = totals.setdefault(row["model_id"], {
                key: row[key] for key in ("model_id", "model_name", "model_version", "parameters_b", "task1_group")
            })
            for key in ("total", "correct", "scored", "invalid", "truncated", "latency_count", "latency_sum_ms",
                        "tokens_in", "tokens_out"):
                item[key] = item.get(key, 0) + row[key]
            item["has_retries"] = item.get("has_retries", False) or row["retry_failed"]
    for item in totals.values():
        valid = item["scored"]
        item["valid_response_rate"] = round(valid / item["total"], 4)
        item["valid_accuracy"] = round(item["correct"] / valid, 4) if valid else None
        item["avg_latency_ms"] = (int(item["latency_sum_ms"] / item["latency_count"])
                                  if item["latency_count"] else None)
        item["score"] = round(item["correct"] / item["total"], 4)
        item["ci95"] = stats.wilson(item["correct"], item["total"])
    ranked = sorted(totals.values(), key=lambda row: (-row["correct"], row["model_id"]))
    for index, row in enumerate(ranked):
        row["rank"] = (ranked[index - 1]["rank"] if index and row["correct"] == ranked[index - 1]["correct"]
                       else index + 1)
    return ranked


def _scale(rows):
    series = []
    previous = None
    for row in sorted((r for r in rows if r["task1_group"] == "qwen3.5"), key=lambda r: r["parameters_b"]):
        accuracy = row["correct"] / row["total"]
        series.append({"model_id": row["model_id"], "parameters_b": row["parameters_b"],
                       "score": row["score"], "avg_latency_ms": row["avg_latency_ms"],
                       "delta_pp": None if previous is None else
                       round(100 * (accuracy - previous), 4)})
        previous = accuracy
    return series


def build(manager, stage, run_ids):
    if len(run_ids) != len(set(run_ids)):
        raise ValueError("任务 ID 重复")
    manifest = coverage.load_manifest()
    roster = task1.roster_for(stage)
    grouped = defaultdict(list)
    versions, protocols, endpoints = set(), set(), {}
    for rid in run_ids:
        run = task1.get_run(manager, rid)
        data = run.get("dataset") or {}
        code = data.get("subject")
        if (not code or code != run.get("subject_code") or not run.get("_question_ids")
                or not (data.get("selected") == data.get("eligible") == run["total"])):
            raise ValueError("汇总需要可追溯的学科全量任务")
        versions.add(data.get("version"))
        protocols.add(run.get("protocol_id"))
        mid = run["model_id"]
        identity = (run.get("model_version"), run.get("_model_endpoint_id"), run.get("parameters_b"),
                    run.get("task1_group"))
        if endpoints.setdefault(mid, identity) != identity:
            raise ValueError("同一模型的服务、版本或分组发生变化，请分批分析")
        grouped[code].append(run)
    if len(versions) != 1 or len(protocols) != 1 or None in protocols:
        raise ValueError("汇总需要相同题库版本和评测协议")
    version = versions.pop()
    if len(grouped) > 1 and not version:
        raise ValueError("跨学科汇总必须提供冻结时的题库版本")
    selected, subjects, seen_ids = {}, [], set()
    for code, runs in sorted(grouped.items()):
        if len(runs) < 2 or {r["model_id"] for r in runs} != set(endpoints):
            raise ValueError("每个学科需要相同的模型名单，且至少包含两个模型")
        ids = runs[0]["_question_ids"]
        if seen_ids.intersection(ids) or any(r["_question_ids"] != ids for r in runs):
            raise ValueError("同卷题号不一致或跨学科题号重复")
        seen_ids.update(ids)
        selected[code] = ids
        # 先核对名单与快照，再由 compare 一次性检查逐题明细、错误率和同卷协议。
        scope = task1.check_scope(runs, stage, roster, lambda run: None)
        if scope["full_results"] != len(runs):
            raise ValueError("存在未通过正式协议或模型分组核验的任务")
        comparison = manager.compare([r["run_id"] for r in runs])
        subjects.append({"subject": code, "scope_ready": scope["scope_ready"], **comparison})
    audit = coverage.audit(manifest, version, selected)
    results = _aggregate(subjects)
    return {"stage": stage, "dataset_version": version, "protocol_id": protocols.pop(),
            "coverage": audit, "class_ready": audit["verified"] and all(s["scope_ready"] for s in subjects),
            "subjects": subjects, "results": results, "qwen_scale": _scale(results) if stage == "task1" else [],
            **{key: sum(s[key] for s in subjects) for key in
               ("common_wrong_count", "disagreement_count", "mixed_correctness_count")}}


def export(report):
    fields = ["stage", "dataset_version", "class_ready", "coverage_reason", "scope_ready", "subject",
              "model_id", "model_name", "model_version", "parameters_b", "task1_group", "correct",
              "total", "score", "invalid", "truncated", "ci95_low", "ci95_high", "common_wrong_count",
              "disagreement_count", "mixed_correctness_count", "run_id", "paper_id", "protocol_id",
              "rank", "valid_accuracy", "valid_response_rate", "avg_latency_ms", "p50_latency_ms",
              "p95_latency_ms", "tokens_in", "tokens_out", "has_retries", "retry_failed"]
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    for section in [report, *report["subjects"]]:
        for row in section["results"]:
            low, high = row["ci95"]
            values = {**section, **row, "stage": report["stage"], "dataset_version": report["dataset_version"],
                      "class_ready": report["class_ready"], "coverage_reason": report["coverage"]["reason"],
                      "subject": section.get("subject", "ALL_SELECTED"), "ci95_low": low, "ci95_high": high}
            writer.writerow({k: ("'" + v if isinstance(v, str) and v.lstrip().startswith(("=", "+", "-", "@"))
                                 else v) for k, v in values.items() if k in fields})
    return buf.getvalue(), "text/csv; charset=utf-8", f"{report['stage']}_summary.csv"
