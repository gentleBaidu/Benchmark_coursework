# -*- coding: utf-8 -*-
"""统计口径的唯一实现：API 报告（runner.report）与 CLI（metrics.summarize）都从这里取数。

- overall()          总体指标：正确率、Wilson 95% 置信区间、有效作答率、截断率、延迟分位、token
- group_rates()      按难度 / 知识点 / 选项数分组的正确率
- mcnemar()          两模型在同一题集上的逐题配对显著性检验（精确二项）
- api_error_kinds()  接口错误按 timeout / rate_limit / auth / server / network 细分
"""
from datetime import datetime
from statistics import median

from backend.evaluator import TRUNCATED_OUTPUT
from backend.model_client import error_kind

Z_95 = 1.959964


def _round(value, digits=4):
    return round(value, digits) if value is not None else None


def _rate(numerator, denominator):
    return numerator / denominator if denominator else None


def wilson(correct: int, total: int, z: float = Z_95):
    """正确率的 Wilson 置信区间；无样本返回 None。"""
    if not total:
        return None
    p = correct / total
    denom = 1 + z * z / total
    centre = (p + z * z / (2 * total)) / denom
    half = z * ((p * (1 - p) / total + z * z / (4 * total * total)) ** 0.5) / denom
    return [_round(max(0.0, centre - half)), _round(min(1.0, centre + half))]


def mcnemar(b: int, c: int) -> float:
    """精确 McNemar（二项检验）。b = A 对 B 错，c = A 错 B 对。返回双侧 p 值。"""
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    # 用相邻二项式系数递推，大题库无需为每一项重新计算组合数。
    term = cumulative = 1
    for i in range(1, k + 1):
        term = term * (n - i + 1) // i
        cumulative += term
    tail = cumulative / (2 ** n)
    return round(min(1.0, 2 * tail), 6)


def percentile(sorted_values: list, pct: float):
    if not sorted_values:
        return None
    index = min(len(sorted_values) - 1, max(0, int(round(pct / 100 * (len(sorted_values) - 1)))))
    return sorted_values[index]


def overall(items: list, run: dict | None = None) -> dict:
    run = run or {}
    scored_items = [r for r in items if r["is_correct"] is not None]
    correct = sum(1 for r in scored_items if r["is_correct"] is True)
    scored, done = len(scored_items), len(items)
    total = run.get("total", done)
    errors = [r.get("error_type", "") for r in items]
    invalid = sum(1 for e in errors if e in ("empty", "invalid_format"))
    api_error = errors.count("api_error")
    truncated = sum(1 for r in items if r.get("error_msg") == TRUNCATED_OUTPUT)
    latencies = sorted(r["latency_ms"] for r in items if r.get("latency_ms") is not None)
    tokens_in = run.get("tokens_in")
    tokens_out = run.get("tokens_out")
    if tokens_in is None:
        tokens_in = sum(r.get("tokens_in") or 0 for r in items)
    if tokens_out is None:
        tokens_out = sum(r.get("tokens_out") or 0 for r in items)
    accuracy = _rate(correct, total)
    price = run.get("price_per_1m") or {}
    cost = None
    if price.get("input") is not None and price.get("output") is not None:
        cost = _round((tokens_in * price["input"] + tokens_out * price["output"]) / 1e6, 4)
    error_counts = api_error_kinds(items)
    elapsed = None
    if run.get("started_at") and run.get("finished_at"):
        elapsed = (datetime.fromisoformat(run["finished_at"]) - datetime.fromisoformat(run["started_at"])).total_seconds()
    return {
        "total": total,
        "done": done,
        "scored": scored,
        "wrong": scored - correct,
        "unanswered": max(0, total - done),
        "completion_rate": _round(_rate(done, total)),
        "final_accuracy": _round(accuracy) if done == total and run.get("status", "succeeded") == "succeeded" else None,
        "correct": correct,
        "accuracy": _round(accuracy),
        "valid_accuracy": _round(_rate(correct, scored)),
        "ci95": wilson(correct, total),
        "valid_ci95": wilson(correct, scored),
        "valid_response_rate": _round(_rate(scored, done)),
        "accuracy_over_total": _round(_rate(correct, total)),
        "valid_over_total": _round(_rate(scored, total)),
        "timeout_rate": _round(_rate(error_counts.get("timeout", 0), total)),
        "elapsed_seconds": elapsed,
        "accuracy_including_invalid": _round(_rate(correct, done - api_error)),
        "invalid": invalid,
        "api_error": api_error,
        "truncated": truncated,
        "truncated_rate": _round(_rate(truncated, total)),
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "cost_cny": cost,
        "latency_sum_ms": sum(latencies),
        "latency_count": len(latencies),
        "avg_latency_ms": int(sum(latencies) / len(latencies)) if latencies else None,
        "p50_latency_ms": median(latencies) if latencies else None,
        "p95_latency_ms": percentile(latencies, 95),
        "max_latency_ms": latencies[-1] if latencies else None,
        "api_error_kinds": error_counts,
        "parse_rules": parse_rules(items),
    }


def parse_rules(items: list) -> dict:
    out = {}
    for r in items:
        rule = r.get("parse_rule") or ""
        if rule:
            out[rule] = out.get(rule, 0) + 1
    return out


def api_error_kinds(items: list) -> dict:
    out = {}
    for r in items:
        if r.get("error_type") != "api_error":
            continue
        kind = error_kind(r.get("error_msg", "")) or "unknown"
        out[kind] = out.get(kind, 0) + 1
    return dict(sorted(out.items(), key=lambda kv: -kv[1]))


def group_rates(items: list, field: str) -> list:
    """按某个字段分组统计正确率。knowledge 是数组（一题可属多个知识点），其余按单值。"""
    acc = {}
    for r in items:
        values = r.get(field) or []
        values = [values] if isinstance(values, str) else list(values)
        for v in values:
            if not v:
                continue
            a = acc.setdefault(str(v), [0, 0])
            a[1] += 1
            a[0] += 1 if r["is_correct"] else 0
    return [{"name": k, "correct": v[0], "total": v[1],
             "rate": _round(_rate(*v)), "ci95": wilson(v[0], v[1])}
            for k, v in sorted(acc.items(), key=lambda kv: (-kv[1][1], kv[0]))]


def by_option_count(items: list) -> list:
    """按选项数量分桶看正确率（题库选项数 2~26 个）。"""
    buckets = {}
    for r in items:
        count = len(r.get("options") or {})
        if count <= 4:
            name = "≤4"
        elif count <= 6:
            name = "5-6"
        else:
            name = "7+"
        b = buckets.setdefault(name, [0, 0])
        b[1] += 1
        b[0] += 1 if r["is_correct"] else 0
    order = ["≤4", "5-6", "7+"]
    return [{"name": k, "correct": v[0], "total": v[1], "rate": _round(_rate(*v)), "ci95": wilson(v[0], v[1])}
            for k in order if k in buckets for v in [buckets[k]]]
